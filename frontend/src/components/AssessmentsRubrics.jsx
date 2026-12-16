import React, { useState, useEffect, useRef } from 'react';
import {
  CircleCheck,
  ClipboardList,
  FileUp,
  Pencil,
  Plus,
  Sparkles,
  Trash2,
  TriangleAlert,
  X,
} from 'lucide-react';
import { api, isAbortError } from '../api';
import ConfirmModal from './ConfirmModal';
import QuestionGeneration, {
  criterionWarnings,
  generateBlockReason,
  generationMarks,
  givenCriteria,
  isBlankCriterion,
} from './QuestionGeneration';
import {
  Alert,
  CardHeader,
  EmptyState,
  FileDropzone,
  LoadingRow,
  PageHeader,
  SearchInput,
  StageText,
  formatMark,
} from './ui';

// Stable React keys for questions and criteria being edited (removed before saving)
let nextRowKey = 0;
const rowKey = () => `row-${++nextRowKey}`;

// How often an open editor re-checks whether Ollama is running (it may be started after the form opens)
const HEALTH_RECHECK_MS = 10000;

const newCriterion = (fields = {}) => ({ _key: rowKey(), name: '', description: '', max_marks: 5, ...fields });

const newQuestion = (questionOrder, criteria) => ({
  _key: rowKey(),
  question_order: questionOrder,
  question_text: '',
  model_answer: '',
  max_marks: '',
  generation: null,
  criteria: criteria || [newCriterion()],
});

export default function AssessmentsRubrics({
  assessments,
  assessmentsLoading,
  assessmentsError,
  refreshAssessments,
  selectedAssessmentId,
  onSelectAssessment
}) {
  const [documents, setDocuments] = useState([]);
  // /health: generation needs Ollama
  const [health, setHealth] = useState(null);
  // Per-question generation progress and errors, by question _key
  const [genState, setGenState] = useState({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [successMsg, setSuccessMsg] = useState(null);

  // Auto-Fill state
  const [autofillLoading, setAutofillLoading] = useState(false);
  const [autofillSuccess, setAutofillSuccess] = useState(null);
  const fileInputRef = useRef(null);

  // Form mode: null (view list) | 'create' | 'edit'
  const [formMode, setFormMode] = useState(null);
  const [editingId, setEditingId] = useState(null);
  // Each opening of the editor is a session; the form as it opened is kept to spot unsaved edits
  const [formSession, setFormSession] = useState(0);
  const formSnapshot = useRef(null);
  // Leaving the editor with unsaved edits waits here for the teacher to confirm
  const [pendingLeave, setPendingLeave] = useState(null);

  // Form fields
  const [title, setTitle] = useState('');
  const [totalMarks, setTotalMarks] = useState(10);
  const [docScope, setDocScope] = useState('ALL');
  const [questions, setQuestions] = useState(() => [newQuestion(1, [newCriterion(), newCriterion()])]);

  // Deletion modal
  const [assessmentToDelete, setAssessmentToDelete] = useState(null);
  const [deleting, setDeleting] = useState(false);

  // List / detail: which saved assessment is shown on the right, and the list filter
  const [viewId, setViewId] = useState(selectedAssessmentId || '');
  const [query, setQuery] = useState('');

  // Documents for the "evidence scope" selector; cancelled if the section closes first
  useEffect(() => {
    const controller = new AbortController();
    api.getDocuments(controller.signal)
      .then((res) => setDocuments(res.documents || []))
      .catch((err) => {
        if (!isAbortError(err)) setError(err.message);
      });
    return () => controller.abort();
  }, []);

  // Check Ollama when the editor opens, then every few seconds while it is open
  useEffect(() => {
    if (!formMode) return undefined;
    let controller = null;
    const check = () => {
      controller?.abort();
      controller = new AbortController();
      api.getHealth(controller.signal)
        .then(setHealth)
        .catch(() => {});
    };
    check();
    const timer = setInterval(check, HEALTH_RECHECK_MS);
    return () => {
      clearInterval(timer);
      controller?.abort();
    };
  }, [formMode, formSession]);

  const openCreateForm = () => {
    setGenState({});
    setFormError(null);
    setTitle('');
    setTotalMarks(10);
    setDocScope('ALL');
    setQuestions([newQuestion(1, [newCriterion(), newCriterion()])]);
    setEditingId(null);
    setFormMode('create');
    setFormSession((n) => n + 1);
    setError(null);
    setSuccessMsg(null);
    setAutofillSuccess(null);
    setAutofillLoading(false);
  };

  const handleAutoFillUpload = async (file) => {
    if (!file) return;

    try {
      setAutofillLoading(true);
      setError(null);
      setAutofillSuccess(null);
      const parsed = await api.parseAssessmentDocument(file);

      if (parsed.title) {
        setTitle(parsed.title);
      }
      if (parsed.total_marks) {
        setTotalMarks(parsed.total_marks);
      }
      if (parsed.doc_scope) {
        setDocScope(parsed.doc_scope);
      }
      if (parsed.questions && parsed.questions.length > 0) {
        setQuestions(parsed.questions.map((q, idx) => ({
          _key: rowKey(),
          question_order: q.question_order || idx + 1,
          question_text: q.question_text || '',
          model_answer: q.model_answer || '',
          needs_model_answer: Boolean(q.needs_model_answer),
          needs_rubric: Boolean(q.needs_rubric),
          stated_marks: q.stated_marks ?? null,
          max_marks: q.max_marks ?? q.stated_marks ?? '',
          generation: q.generation || null,
          // No placeholder criterion: a question without a rubric stays empty and flagged
          criteria: (q.criteria || []).map(c => newCriterion({
            name: c.name || '',
            description: c.description || '',
            max_marks: parseFloat(c.max_marks) || 5
          }))
        })));
        setGenState({});
    setFormError(null);
      }

      setAutofillSuccess(
        `Filled in from "${file.name}". Check the questions, tables and marks before saving.`
      );
    } catch (err) {
      setError(err.message || 'Failed to auto-fill from document.');
    } finally {
      setAutofillLoading(false);
      if (fileInputRef.current) {
        fileInputRef.current.value = '';
      }
    }
  };

  const openEditForm = (assessment) => {
    setGenState({});
    setFormError(null);
    setTitle(assessment.title);
    setTotalMarks(assessment.total_marks);
    setDocScope(assessment.doc_scope || 'ALL');

    if (assessment.questions && assessment.questions.length > 0) {
      setQuestions(assessment.questions.map((q, idx) => ({
        _key: rowKey(),
        id: q.id,
        question_order: q.question_order || idx + 1,
        question_text: q.question_text || '',
        model_answer: q.model_answer || '',
        max_marks: q.max_marks ?? '',
        generation: q.generation || null,
        criteria: (q.criteria && q.criteria.length > 0 ? q.criteria : []).map(c => newCriterion({
          name: c.name,
          description: c.description,
          max_marks: c.max_marks,
          warnings: q.generation?.criterion_warnings?.[c.name] || [],
        }))
      })));
    } else {
      setQuestions([
        {
          ...newQuestion(1, (assessment.criteria || []).map(c => newCriterion({
            name: c.name,
            description: c.description,
            max_marks: c.max_marks
          }))),
          question_text: assessment.question || '',
          model_answer: assessment.model_answer || '',
        }
      ]);
    }

    setEditingId(assessment.id);
    setFormMode('edit');
    setFormSession((n) => n + 1);
    setError(null);
    setSuccessMsg(null);
  };

  const handleAddQuestion = () => {
    setQuestions((prev) => [...prev, newQuestion(prev.length + 1)]);
  };

  const handleRemoveQuestion = (qIndex) => {
    if (questions.length <= 1) {
      setError('An assessment must have at least one question.');
      return;
    }
    const removedKey = questions[qIndex]._key;
    setQuestions((prev) => prev
      .filter((_, i) => i !== qIndex)
      .map((q, idx) => ({ ...q, question_order: idx + 1 })));
    setGenState((prev) => {
      const next = { ...prev };
      delete next[removedKey];
      return next;
    });
  };

  // All edits below copy the question / criterion they change instead of mutating it
  const updateQuestion = (qIndex, change) => {
    setQuestions((prev) => prev.map((q, i) => (i === qIndex ? change(q) : q)));
  };

  // Editing generated text marks the generation record as edited
  const markEdited = (q, field) => {
    const g = q.generation;
    if (!g || g.edited) return g;
    const touched = field === 'model_answer' ? g.model_answer === 'generated' : g.rubric === 'generated';
    return touched ? { ...g, edited: true } : g;
  };

  const handleQuestionChange = (qIndex, field, value) => {
    updateQuestion(qIndex, (q) => ({
      ...q,
      [field]: value,
      ...(field === 'model_answer' ? { generation: markEdited(q, 'model_answer') } : {}),
    }));
  };

  const handleAddCriterion = (qIndex) => {
    updateQuestion(qIndex, (q) => ({
      ...q,
      generation: markEdited(q, 'rubric'),
      criteria: [...q.criteria, newCriterion()],
    }));
  };

  // A question flagged as missing its rubric, or whose rubric was generated, may be left with none
  // (to generate again); any other question keeps at least one criterion
  const canRemoveLastCriterion = (q) => Boolean(q.needs_rubric) || q.generation?.rubric === 'generated';

  const handleRemoveCriterion = (qIndex, critIndex) => {
    if (questions[qIndex].criteria.length <= 1 && !canRemoveLastCriterion(questions[qIndex])) {
      setError(`Question #${qIndex + 1} must have at least one rubric criterion.`);
      return;
    }
    updateQuestion(qIndex, (q) => ({
      ...q,
      generation: markEdited(q, 'rubric'),
      criteria: q.criteria.filter((_, i) => i !== critIndex),
    }));
  };

  const handleCriterionChange = (qIndex, critIndex, field, value) => {
    const newValue = field === 'max_marks' ? (parseFloat(value) || 0) : value;
    updateQuestion(qIndex, (q) => ({
      ...q,
      generation: markEdited(q, 'rubric'),
      criteria: q.criteria.map((c, i) => {
        if (i !== critIndex) return c;
        // The warnings were about the generated points; once the teacher rewrites them they no longer apply
        return field === 'description' ? { ...c, description: newValue, warnings: [] } : { ...c, [field]: newValue };
      }),
    }));
  };

  // ---- Generation from the textbook ----
  const questionsRef = useRef(questions);
  questionsRef.current = questions;
  const updateByKey = (key, change) => {
    setQuestions((prev) => prev.map((q) => (q._key === key ? change(q) : q)));
  };
  const setGen = (key, value) => setGenState((prev) => ({ ...prev, [key]: value }));

  const readyDocs = documents.filter((d) => d.status === 'ready');
  const hasReadyDocument = docScope === 'ALL'
    ? readyDocs.length > 0
    : docScope.split(',').some((id) => readyDocs.some((d) => d.id === id.trim()));
  const scopeLabel = docScope === 'ALL'
    ? 'all indexed documents'
    : docScope.split(',').map((id) => documents.find((d) => d.id === id.trim())?.title || id).join(', ');
  const ollamaReady = health ? health.ollama_ready : undefined;
  const blockReasonFor = (q) => generateBlockReason({ ollamaReady, marks: generationMarks(q), hasReadyDocument });

  // Runs one question; resolves when finished. Errors are shown on that question only.
  const generateQuestion = async (key) => {
    const q = questionsRef.current.find((x) => x._key === key);
    if (!q) {
      // Removed while queued: clear its state so the form is not left waiting on it
      setGen(key, { status: 'idle', error: null });
      return;
    }
    const reason = blockReasonFor(q);
    if (reason) {
      setGen(key, { status: 'idle', error: `${reason}.` });
      return;
    }
    const hadAnswer = Boolean(q.model_answer.trim());
    // Empty criterion rows are not sent: they would fail the request and are not a rubric
    const given = givenCriteria(q);
    const hadRubric = given.length > 0;
    const body = {
      question_text: q.question_text,
      max_marks: generationMarks(q),
      doc_scope: docScope,
    };
    if (hadAnswer) body.model_answer = q.model_answer;
    if (hadRubric) {
      body.criteria = given.map((c) => ({
        name: c.name, description: c.description, max_marks: parseFloat(c.max_marks) || 0,
      }));
    }
    setGen(key, { status: 'running', error: null });
    try {
      const res = await api.generateQuestion(body);
      updateByKey(key, (cur) => {
        // Decide against the current state: text the teacher typed during the run is never replaced
        const fillAnswer = !cur.model_answer.trim() && Boolean((res.model_answer || '').trim());
        // Only empty rows (or none) count as no rubric; generated criteria replace the empty rows
        const fillRubric = cur.criteria.every(isBlankCriterion) && (res.criteria || []).length > 0;
        const prev = cur.generation;
        const generation = {
          model_answer: fillAnswer ? 'generated' : (prev?.model_answer || 'teacher'),
          rubric: fillRubric ? 'generated' : (prev?.rubric || 'teacher'),
          edited: prev?.edited || false,
          model: res.model,
          generated_at: new Date().toISOString(),
          sources: res.sources || [],
          warnings: (res.criteria || []).flatMap((c) => c.warnings || []),
          uncovered_parts: res.uncovered_parts || [],
        };
        let criteria = cur.criteria;
        if (fillRubric) {
          criteria = res.criteria.map((c) => newCriterion({
            name: c.name,
            description: c.description,
            max_marks: c.max_marks,
            warnings: c.warnings || [],
          }));
        } else if (hadRubric && res.criteria?.length === givenCriteria(cur).length) {
          // The reply's criteria are the non-empty rows that were sent, in order
          let i = 0;
          criteria = cur.criteria.map((c) => (
            isBlankCriterion(c) ? c : { ...c, warnings: res.criteria[i++].warnings || [] }
          ));
        }
        return {
          ...cur,
          model_answer: fillAnswer ? res.model_answer : cur.model_answer,
          criteria,
          generation,
        };
      });
      setGen(key, { status: 'idle', error: null });
    } catch (err) {
      setGen(key, { status: 'idle', error: err.message || 'Generation failed.' });
    }
  };

  const isFlagged = (q) =>
    (q.needs_model_answer && !q.model_answer.trim()) || (q.needs_rubric && givenCriteria(q).length === 0);
  const flaggedKeys = questions.filter(isFlagged).map((q) => q._key);
  const generatingAny = Object.values(genState).some((g) => g.status === 'running' || g.status === 'queued');

  // One question after another: a local model is the bottleneck
  const generateAllMissing = async () => {
    const keys = flaggedKeys;
    setGenState((prev) => {
      const next = { ...prev };
      keys.forEach((k) => { next[k] = { status: 'queued', error: null }; });
      return next;
    });
    for (const key of keys) {
      await generateQuestion(key);
    }
  };

  // Overall criteria sum across all questions
  const totalCriteriaSum = questions.reduce(
    (sum, q) => sum + q.criteria.reduce((s, c) => s + (parseFloat(c.max_marks) || 0), 0),
    0
  );
  const marksMatch = Math.abs(totalCriteriaSum - parseFloat(totalMarks || 0)) < 0.01;

  // A save problem is shown at the top and again beside the Save button, and scrolled into view
  const [formError, setFormError] = useState(null);
  const formErrorRef = useRef(null);
  const fail = (message) => {
    setError(message);
    setFormError(message);
  };
  useEffect(() => {
    if (formError) formErrorRef.current?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, [formError]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError(null);
    setFormError(null);
    setSuccessMsg(null);

    // Validation
    if (!title.trim()) {
      fail('Assessment title is required.');
      return;
    }
    if (questions.length === 0) {
      fail('At least one question is required.');
      return;
    }

    for (let qIdx = 0; qIdx < questions.length; qIdx++) {
      const q = questions[qIdx];
      if (!q.question_text.trim()) {
        fail(`Question #${qIdx + 1}: Question text / prompt is required.`);
        return;
      }
      if (!q.model_answer.trim()) {
        fail(`Question #${qIdx + 1}: Authoritative model answer is required.`);
        return;
      }
      if (!q.criteria || q.criteria.length === 0) {
        fail(`Question #${qIdx + 1}: At least one rubric criterion is required.`);
        return;
      }
      for (let cIdx = 0; cIdx < q.criteria.length; cIdx++) {
        const c = q.criteria[cIdx];
        if (!c.name.trim()) {
          fail(`Question #${qIdx + 1}, Criterion #${cIdx + 1}: Name is required.`);
          return;
        }
        if (!c.description.trim()) {
          fail(`Question #${qIdx + 1}, Criterion #${cIdx + 1}: Description is required.`);
          return;
        }
        if (c.max_marks <= 0) {
          fail(`Question #${qIdx + 1}, Criterion #${cIdx + 1}: Marks must be greater than 0.`);
          return;
        }
      }
    }

    if (!marksMatch) {
      fail(
        `Sum of criterion marks (${totalCriteriaSum.toFixed(2)}) must equal total maximum marks (${parseFloat(totalMarks).toFixed(2)}).`
      );
      return;
    }

    const payload = {
      title: title.trim(),
      question: questions[0]?.question_text?.trim() || '',
      model_answer: questions[0]?.model_answer?.trim() || '',
      total_marks: parseFloat(totalMarks),
      doc_scope: docScope,
      criteria: questions.flatMap(q => q.criteria.map(c => ({
        name: c.name.trim(),
        description: c.description.trim(),
        max_marks: parseFloat(c.max_marks)
      }))),
      questions: questions.map((q, idx) => ({
        question_order: idx + 1,
        question_text: q.question_text.trim(),
        model_answer: q.model_answer.trim(),
        max_marks: q.criteria.reduce((sum, c) => sum + (parseFloat(c.max_marks) || 0), 0),
        generation: q.generation ? { ...q.generation, criterion_warnings: criterionWarnings(q) } : null,
        criteria: q.criteria.map(c => ({
          name: c.name.trim(),
          description: c.description.trim(),
          max_marks: parseFloat(c.max_marks)
        }))
      }))
    };

    try {
      setLoading(true);
      if (formMode === 'create') {
        const created = await api.createAssessment(payload);
        setSuccessMsg(`"${created.title}" saved with ${questions.length} ${questions.length === 1 ? 'question' : 'questions'}.`);
        onSelectAssessment(created.id);
        setViewId(created.id);
      } else {
        const updated = await api.updateAssessment(editingId, payload);
        setSuccessMsg(`"${updated.title}" updated.`);
      }
      setFormMode(null);
      await refreshAssessments();
    } catch (err) {
      fail(err.message || 'Failed to save assessment.');
    } finally {
      setLoading(false);
    }
  };

  const confirmDelete = async () => {
    if (!assessmentToDelete) return;
    try {
      setDeleting(true);
      await api.deleteAssessment(assessmentToDelete.id);
      setSuccessMsg(`"${assessmentToDelete.title}" deleted.`);
      if (selectedAssessmentId === assessmentToDelete.id) {
        onSelectAssessment('');
      }
      setAssessmentToDelete(null);
      await refreshAssessments();
    } catch (err) {
      setAssessmentToDelete(null);
      setError(err.message || 'Failed to delete assessment.');
    } finally {
      setDeleting(false);
    }
  };

  // The editor's content without the React row keys, to compare against how it opened
  const formSignature = () => JSON.stringify({
    title,
    totalMarks: String(totalMarks),
    docScope,
    questions: questions.map(({ _key, criteria, ...rest }) => ({
      ...rest,
      criteria: criteria.map(({ _key: _ck, ...c }) => ({ ...c, max_marks: String(c.max_marks) })),
    })),
  });

  useEffect(() => {
    formSnapshot.current = formMode ? formSignature() : null;
    // only when the editor opens or closes, never on each keystroke
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [formMode, formSession]);

  const hasUnsavedEdits = () =>
    formMode !== null && formSnapshot.current !== null && formSignature() !== formSnapshot.current;

  // Run `action` now, or after the teacher agrees to drop the edits
  const leaveEditor = (action) => {
    if (hasUnsavedEdits()) setPendingLeave(() => action);
    else action();
  };

  const q = query.trim().toLowerCase();
  const visible = q ? assessments.filter((a) => a.title.toLowerCase().includes(q)) : assessments;
  const viewed = assessments.find((a) => a.id === viewId) || assessments.find((a) => a.id === selectedAssessmentId) || assessments[0];

  const renderEditor = () => (
    <section className="card detail-card">
      <div className="detail-head">
        <div>
          <h2 className="detail-title">{formMode === 'create' ? 'New assessment' : 'Edit assessment'}</h2>
          <p className="detail-sub">Questions, model answers and the rubric each answer is marked against.</p>
        </div>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => leaveEditor(() => setFormMode(null))}>
          <X size={16} aria-hidden="true" />
          Close
        </button>
      </div>

      <div className="detail-body">
        {formMode === 'create' && (
          <div className="form-group" style={{ marginBottom: 22 }}>
            <span className="form-label">Fill in from a question paper (optional)</span>
            <FileDropzone
              accept=".pdf,.docx,.txt,.md"
              onFile={handleAutoFillUpload}
              disabled={autofillLoading}
              inputRef={fileInputRef}
              icon={FileUp}
              title={autofillLoading ? 'Reading the document…' : 'Drop a question paper or marking scheme'}
              hint="Satyank pulls out the title, questions, tables and rubric criteria. PDF, DOCX or TXT."
            />
            {autofillLoading && <div style={{ marginTop: 10 }}><StageText>Extracting questions, tables and rubric…</StageText></div>}
            {autofillSuccess && <div style={{ marginTop: 12 }}><Alert tone="success">{autofillSuccess}</Alert></div>}
          </div>
        )}

        <form onSubmit={handleSubmit} noValidate>
          <div className="form-group">
            <label className="form-label" htmlFor="assessment-title">Title</label>
            <input
              id="assessment-title"
              type="text"
              className="form-input"
              placeholder="e.g. Operating systems final exam"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              required
            />
          </div>

          <div className="grid-2">
            <div className="form-group">
              <label className="form-label" htmlFor="assessment-total-marks">Total marks</label>
              <div className="row" style={{ flexWrap: 'nowrap' }}>
                <input
                  id="assessment-total-marks"
                  type="number"
                  step="0.5"
                  min="0.5"
                  className="form-input"
                  value={totalMarks}
                  onChange={(e) => setTotalMarks(e.target.value)}
                  required
                />
                <button
                  type="button"
                  className="btn btn-secondary"
                  title="Set the total to the sum of the criteria"
                  onClick={() => setTotalMarks(totalCriteriaSum)}
                >
                  Use sum ({formatMark(totalCriteriaSum)})
                </button>
              </div>
            </div>

            <div className="form-group">
              <label className="form-label" htmlFor="assessment-doc-scope">Reference material to check against</label>
              <select
                id="assessment-doc-scope"
                className="form-select"
                value={docScope}
                onChange={(e) => setDocScope(e.target.value)}
              >
                <option value="ALL">All indexed documents</option>
                {documents.map((d) => (
                  <option key={d.id} value={d.id}>Only {d.title}</option>
                ))}
              </select>
            </div>
          </div>

          <div className="flex-between" style={{ margin: '8px 0 12px', gap: 12, flexWrap: 'wrap' }}>
            <div>
              <h3 className="section-title" style={{ marginBottom: 2 }}>Questions ({questions.length})</h3>
              <span className={`balance ${marksMatch ? 'ok' : 'off'}`}>
                {marksMatch ? <CircleCheck size={15} aria-hidden="true" /> : <TriangleAlert size={15} aria-hidden="true" />}
                Criteria add up to {formatMark(totalCriteriaSum)} of {formatMark(parseFloat(totalMarks || 0))} marks
                {marksMatch ? '' : ': they must match the total'}
              </span>
            </div>
            <div className="row">
              {flaggedKeys.length > 0 && (
                <span
                  title={
                    !hasReadyDocument ? 'Upload a textbook first'
                      : ollamaReady === false ? "Generation needs Ollama, which isn't running" : undefined
                  }
                  style={{ display: 'inline-flex' }}
                >
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    disabled={generatingAny || !hasReadyDocument || ollamaReady === false}
                    onClick={generateAllMissing}
                  >
                    <Sparkles size={15} aria-hidden="true" />
                    Generate all missing ({flaggedKeys.length})
                  </button>
                </span>
              )}
              <button type="button" className="btn btn-secondary btn-sm" onClick={handleAddQuestion}>
                <Plus size={15} aria-hidden="true" />
                Add question
              </button>
            </div>
          </div>

          {questions.map((question, qIdx) => {
            const critSum = question.criteria.reduce((s2, c) => s2 + (parseFloat(c.max_marks) || 0), 0);
            const genBusy = ['running', 'queued'].includes(genState[question._key]?.status);
            const qSubtotal = question.criteria.length > 0 ? critSum : (parseFloat(question.max_marks) || 0);
            return (
              <div key={question._key} className="editor-question">
                <div className="editor-question-head">
                  <h4>
                    Question {qIdx + 1}
                    <span className="badge badge-neutral">{formatMark(qSubtotal)} marks</span>
                  </h4>
                  {questions.length > 1 && (
                    <button type="button" className="btn btn-ghost danger btn-sm" onClick={() => handleRemoveQuestion(qIdx)}>
                      <Trash2 size={15} aria-hidden="true" />
                      Remove question
                    </button>
                  )}
                </div>

                <div className="form-group">
                  <label className="form-label" htmlFor={`q-${question._key}-text`}>Question as given to students</label>
                  <textarea
                    id={`q-${question._key}-text`}
                    className="form-textarea"
                    rows="2"
                    placeholder="e.g. Distinguish passive and active attacks."
                    value={question.question_text}
                    onChange={(e) => handleQuestionChange(qIdx, 'question_text', e.target.value)}
                    required
                  />
                </div>

                <QuestionGeneration
                  question={question}
                  state={genState[question._key]}
                  scopeLabel={scopeLabel}
                  blockReason={blockReasonFor(question)}
                  onMarksChange={(v) => handleQuestionChange(qIdx, 'max_marks', v)}
                  onGenerate={() => generateQuestion(question._key)}
                />

                <div className="form-group">
                  <label className="form-label" htmlFor={`q-${question._key}-model`}>Model answer</label>
                  <textarea
                    id={`q-${question._key}-model`}
                    className="form-textarea"
                    rows="4"
                    placeholder="The full answer you expect, with every concept a student should cover."
                    value={question.model_answer}
                    disabled={genBusy}
                    onChange={(e) => handleQuestionChange(qIdx, 'model_answer', e.target.value)}
                    required
                  />
                </div>

                <div className="flex-between" style={{ margin: '4px 0 8px' }}>
                  <span className="form-label" style={{ margin: 0 }}>Rubric criteria ({question.criteria.length})</span>
                  <button type="button" className="btn btn-ghost btn-sm" disabled={genBusy} onClick={() => handleAddCriterion(qIdx)}>
                    <Plus size={15} aria-hidden="true" />
                    Add criterion
                  </button>
                </div>

                {question.criteria.map((crit, cIdx) => (
                  <div key={crit._key} className="editor-criterion">
                    <div className="editor-criterion-grid">
                      <div className="form-group" style={{ marginBottom: 10 }}>
                        <label className="form-label" htmlFor={`c-${crit._key}-name`}>Criterion {cIdx + 1}</label>
                        <input
                          id={`c-${crit._key}-name`}
                          type="text"
                          className="form-input"
                          placeholder="e.g. Definition of cybersecurity"
                          value={crit.name}
                          disabled={genBusy}
                          onChange={(e) => handleCriterionChange(qIdx, cIdx, 'name', e.target.value)}
                          required
                        />
                      </div>
                      <div className="form-group" style={{ marginBottom: 10 }}>
                        <label className="form-label" htmlFor={`c-${crit._key}-marks`}>Marks</label>
                        <input
                          id={`c-${crit._key}-marks`}
                          type="number"
                          step="0.5"
                          min="0.5"
                          className="form-input"
                          value={crit.max_marks}
                          disabled={genBusy}
                          onChange={(e) => handleCriterionChange(qIdx, cIdx, 'max_marks', e.target.value)}
                          required
                        />
                      </div>
                    </div>
                    <div className="form-group" style={{ marginBottom: 0 }}>
                      <label className="form-label" htmlFor={`c-${crit._key}-desc`}>What the answer must show</label>
                      <textarea
                        id={`c-${crit._key}-desc`}
                        className="form-textarea"
                        rows="2"
                        placeholder="The facts or steps a student must state to earn these marks."
                        value={crit.description}
                        disabled={genBusy}
                          onChange={(e) => handleCriterionChange(qIdx, cIdx, 'description', e.target.value)}
                        required
                      />
                    </div>
                    {(crit.warnings || []).map((w) => (
                      <p key={w} style={{ margin: '6px 0 0', fontSize: 13, color: 'var(--warn)' }}>
                        <TriangleAlert size={14} aria-hidden="true" style={{ verticalAlign: '-2px', marginRight: 4 }} />
                        {w}
                      </p>
                    ))}
                    {(question.criteria.length > 1 || canRemoveLastCriterion(question)) && (
                      <div style={{ textAlign: 'right', marginTop: 6 }}>
                        <button type="button" className="btn btn-ghost danger btn-sm" disabled={genBusy} onClick={() => handleRemoveCriterion(qIdx, cIdx)}>
                          Remove criterion
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            );
          })}

          {formError && (
            <div ref={formErrorRef} style={{ marginTop: 14 }}>
              <Alert tone="danger">{formError}</Alert>
            </div>
          )}
          <div className="submit-row" style={{ justifyContent: 'flex-end' }}>
            <button type="button" className="btn btn-secondary" onClick={() => leaveEditor(() => setFormMode(null))}>Cancel</button>
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading ? 'Saving…' : formMode === 'create' ? 'Save assessment' : 'Save changes'}
            </button>
          </div>
        </form>
      </div>
    </section>
  );

  const renderRubric = (a) => {
    const isSelected = selectedAssessmentId === a.id;
    const qs = a.questions && a.questions.length > 0
      ? a.questions
      : [{ question_order: 1, question_text: a.question, max_marks: a.total_marks, criteria: a.criteria || [] }];
    return (
      <section className="card detail-card">
        <div className="detail-head">
          <div style={{ minWidth: 0 }}>
            <h2 className="detail-title">{a.title}</h2>
            <p className="detail-sub">
              {formatMark(a.total_marks)} marks, {qs.length} {qs.length === 1 ? 'question' : 'questions'},{' '}
              {a.criteria?.length || 0} criteria
            </p>
          </div>
          <div className="row">
            {isSelected ? (
              <span className="badge badge-primary"><CircleCheck size={13} aria-hidden="true" />Used for grading</span>
            ) : (
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => onSelectAssessment(a.id)}>
                Use for grading
              </button>
            )}
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => openEditForm(a)}>
              <Pencil size={15} aria-hidden="true" />
              Edit
            </button>
            <button
              type="button"
              className="btn btn-ghost danger btn-sm btn-icon"
              onClick={() => setAssessmentToDelete(a)}
              aria-label={`Delete ${a.title}`}
              title="Delete"
            >
              <Trash2 size={16} aria-hidden="true" />
            </button>
          </div>
        </div>
        <div className="detail-body">
          {qs.map((question, qIdx) => (
            <div key={question.id || qIdx} className="detail-section">
              <div className="flex-between" style={{ alignItems: 'flex-start', gap: 12 }}>
                <h3 className="section-title" style={{ marginBottom: 6 }}>
                  {qs.length > 1 ? `Question ${question.question_order || qIdx + 1}` : 'Question'}
                </h3>
                <span className="badge badge-neutral">{formatMark(question.max_marks)} marks</span>
              </div>
              <p className="prose" style={{ marginBottom: 12 }}>{question.question_text}</p>
              <ul className="rubric-list">
                {(question.criteria || []).map((c) => (
                  <li key={c.id || c.name}>
                    <div>
                      <strong>{c.name}</strong>
                      <div className="rubric-desc">{c.description}</div>
                      {(question.generation?.criterion_warnings?.[c.name] || []).map((w) => (
                        <p key={w} style={{ margin: '4px 0 0', fontSize: 13, color: 'var(--warn)' }}>
                          <TriangleAlert size={14} aria-hidden="true" style={{ verticalAlign: '-2px', marginRight: 4 }} />
                          {w}
                        </p>
                      ))}
                    </div>
                    <span className="rubric-marks">{formatMark(c.max_marks)} marks</span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </section>
    );
  };

  return (
    <div>
      <PageHeader
        title="Assessments & rubrics"
        subtitle="Each assessment holds the questions, a model answer and the rubric criteria that answers are marked against."
        actions={
          <button type="button" className="btn btn-primary" onClick={() => leaveEditor(openCreateForm)}>
            <Plus size={16} aria-hidden="true" />
            New assessment
          </button>
        }
      />

      {error && <Alert tone="danger">{error}</Alert>}
      {successMsg && <Alert tone="success">{successMsg}</Alert>}

      <div className="split">
        <aside className="card list-card" aria-label="Saved assessments">
          <div className="list-card-head">
            <h2 className="card-title">Saved assessments</h2>
            <p className="card-description">{assessments.length} in total</p>
            {assessments.length > 3 && (
              <div className="list-tools">
                <SearchInput value={query} onChange={setQuery} placeholder="Search assessments" />
              </div>
            )}
          </div>
          <div className="list-scroll">
            {assessmentsError ? (
              <div style={{ padding: 8 }}>
                <Alert
                  tone="danger"
                  action={<button type="button" className="btn btn-secondary btn-sm" onClick={refreshAssessments}>Retry</button>}
                >
                  {assessmentsError}
                </Alert>
              </div>
            ) : assessments.length === 0 && assessmentsLoading ? (
              <LoadingRow>Loading assessments…</LoadingRow>
            ) : assessments.length === 0 ? (
              <EmptyState icon={ClipboardList} title="No assessments yet">
                Create one with a question, a model answer and a rubric.
              </EmptyState>
            ) : visible.length === 0 ? (
              <p className="muted" style={{ padding: 14, fontSize: 14 }}>No assessment matches “{query}”.</p>
            ) : (
              visible.map((a) => {
                const isViewed = !formMode && viewed?.id === a.id;
                const qCount = a.questions?.length || 1;
                return (
                  <div key={a.id} className={`record-row${isViewed ? ' selected' : ''}`}>
                    <button
                      type="button"
                      className="record-open"
                      onClick={() => leaveEditor(() => {
                        setViewId(a.id);
                        setFormMode(null);
                      })}
                      aria-current={isViewed ? 'true' : undefined}
                    >
                      <span className="record-status idle"><ClipboardList size={17} aria-hidden="true" /></span>
                      <span className="record-text">
                        <span className="record-name">{a.title}</span>
                        <span className="record-meta">
                          {qCount} {qCount === 1 ? 'question' : 'questions'}, {a.criteria?.length || 0} criteria
                          {selectedAssessmentId === a.id ? ', used for grading' : ''}
                        </span>
                      </span>
                      <span className="record-score muted">{formatMark(a.total_marks)}</span>
                    </button>
                  </div>
                );
              })
            )}
          </div>
        </aside>

        {formMode !== null ? renderEditor() : viewed ? renderRubric(viewed) : (
          <section className="card">
            <EmptyState
              icon={ClipboardList}
              title="Set up your first assessment"
            >
              Write the question and model answer, then split the marks into rubric criteria. You can also fill
              it in from a question paper.
            </EmptyState>
          </section>
        )}
      </div>

      {pendingLeave && (
        <ConfirmModal
          title="Discard your changes?"
          confirmLabel="Discard changes"
          icon={TriangleAlert}
          onConfirm={() => {
            const action = pendingLeave;
            setPendingLeave(null);
            action();
          }}
          onCancel={() => setPendingLeave(null)}
        >
          <p>
            {formMode === 'create' ? 'This new assessment is not saved.' : 'Your edits to this assessment are not saved.'}{' '}
            If you leave now, the questions, model answers and criteria you changed are lost.
          </p>
        </ConfirmModal>
      )}

      {assessmentToDelete && (
        <ConfirmModal
          title="Delete this assessment?"
          confirmLabel="Delete assessment"
          busy={deleting}
          onConfirm={confirmDelete}
          onCancel={() => setAssessmentToDelete(null)}
        >
          <p>
            <strong>{assessmentToDelete.title}</strong>: its questions, model answers and rubric will be removed.
            Answers already graded against it stay in Results.
          </p>
        </ConfirmModal>
      )}
    </div>
  );
}
