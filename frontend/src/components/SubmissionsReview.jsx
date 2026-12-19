import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CircleCheck,
  CircleX,
  ClipboardList,
  Clock3,
  Copy,
  EyeOff,
  Inbox,
  Loader2,
  PenLine,
  RefreshCw,
  RotateCcw,
  Send,
  Sparkles,
  TriangleAlert,
} from 'lucide-react';
import { api, isAbortError } from '../api';
import ConfirmModal from './ConfirmModal';
import GradeDetail from './ui/GradeDetail';
import {
  Alert,
  CardHeader,
  EmptyState,
  LoadingRow,
  PageHeader,
  ProgressBar,
  StatTile,
  StatusBadge,
  Switch,
  formatDateTime,
  formatMark,
  percentOf,
  scoreBand,
} from './ui';

const BATCH_POLL_MS = 2000;
const ACTIVE_BATCH_KEY = 'satyank.activeSubmissionBatchId';

// Backend submission_status -> what the teacher sees
const STATUS_VIEW = {
  submitted: { badge: 'queued', label: 'Awaiting grading', band: 'idle' },
  queued: { badge: 'queued', label: 'Queued in a batch', band: 'idle' },
  grading: { badge: 'processing', label: 'Being graded', band: 'idle' },
  graded: { badge: 'review', label: 'Awaiting your review', band: 'warn' },
  published: { badge: 'completed', label: 'Published', band: 'pass' },
  grading_failed: { badge: 'failed', label: 'Grading failed', band: 'fail' },
  extraction_failed: { badge: 'failed', label: 'Unreadable file', band: 'fail' },
};
const GRADABLE = new Set(['submitted', 'graded', 'grading_failed', 'extraction_failed']);
const ELIGIBLE_FOR_ALL = new Set(['submitted', 'grading_failed', 'extraction_failed']);

function statusOf(sub) {
  return STATUS_VIEW[sub.submission_status] || { badge: sub.submission_status, label: sub.submission_status, band: 'idle' };
}

function StatusIcon({ status }) {
  const props = { size: 17, 'aria-hidden': true };
  if (status === 'published') return <CircleCheck {...props} />;
  if (status === 'graded') return <TriangleAlert {...props} />;
  if (status === 'grading_failed' || status === 'extraction_failed') return <CircleX {...props} />;
  if (status === 'grading' || status === 'queued') return <Loader2 {...props} className="spin" />;
  return <Clock3 {...props} />;
}

export default function SubmissionsReview({ assessments, assessmentsLoading, assessmentsError, selectedAssessmentId, onSelectAssessment, onGoTo }) {
  const [submissions, setSubmissions] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [checked, setChecked] = useState([]);
  const [activeId, setActiveId] = useState(null);
  const [record, setRecord] = useState(null);
  const [recordLoading, setRecordLoading] = useState(false);
  const [generateFeedback, setGenerateFeedback] = useState(true);

  // One grading request at a time from this page; the server also refuses duplicates
  const [gradingId, setGradingId] = useState(null);
  const [elapsed, setElapsed] = useState(0);
  const [busyAction, setBusyAction] = useState(null); // 'publish' | 'unpublish' | 'marks' | 'batch'
  const [confirm, setConfirm] = useState(null); // 'publish' | 'unpublish' | 'regrade'

  const [editing, setEditing] = useState(false);
  const [draftMarks, setDraftMarks] = useState({});
  const [markErrors, setMarkErrors] = useState({});
  const [reason, setReason] = useState('');

  const [batchJob, setBatchJob] = useState(null);
  const listRequest = useRef(null);

  const assessmentId = selectedAssessmentId;
  const selectedAssessment = assessments.find((a) => a.id === assessmentId);

  useEffect(() => {
    if (assessments.length && !assessments.some((a) => a.id === selectedAssessmentId)) {
      onSelectAssessment(assessments[0].id);
    }
  }, [assessments, selectedAssessmentId, onSelectAssessment]);

  const loadSubmissions = useCallback(async ({ quiet = false } = {}) => {
    if (!assessmentId) return;
    listRequest.current?.abort();
    const controller = new AbortController();
    listRequest.current = controller;
    if (!quiet) setLoading(true);
    try {
      const data = await api.getSubmissions(assessmentId);
      if (controller.signal.aborted) return;
      setSubmissions(data.submissions || []);
      setError(null);
    } catch (err) {
      if (!isAbortError(err)) setError(err.message || 'Could not load submissions.');
    } finally {
      if (listRequest.current === controller) {
        listRequest.current = null;
        setLoading(false);
      }
    }
  }, [assessmentId]);

  useEffect(() => {
    setChecked([]);
    setActiveId(null);
    setRecord(null);
    loadSubmissions();
  }, [loadSubmissions]);

  const active = submissions.find((s) => s.id === activeId) || null;
  const activeRecordId = active?.grading_record_id || null;

  // Load the full result of the opened submission
  const loadRecord = useCallback(async (recordId) => {
    if (!recordId) {
      setRecord(null);
      return;
    }
    setRecordLoading(true);
    try {
      setRecord(await api.getGradingRecord(recordId));
    } catch (err) {
      setRecord(null);
      setError(err.message || 'Could not open the grading result.');
    } finally {
      setRecordLoading(false);
    }
  }, []);

  useEffect(() => {
    setEditing(false);
    loadRecord(activeRecordId);
  }, [activeRecordId, loadRecord]);

  // Elapsed-time counter while a submission is being graded
  useEffect(() => {
    if (!gradingId) return undefined;
    setElapsed(0);
    const started = Date.now();
    const timer = setInterval(() => setElapsed(Math.round((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(timer);
  }, [gradingId]);

  // ── Batch: restore and poll ──────────────────────────────────────────────────
  useEffect(() => {
    const saved = localStorage.getItem(ACTIVE_BATCH_KEY);
    if (!saved) return;
    api.getBatchStatus(saved).then(setBatchJob).catch(() => localStorage.removeItem(ACTIVE_BATCH_KEY));
  }, []);

  const pollingId = batchJob && batchJob.status === 'processing' ? batchJob.batch_id : null;
  useEffect(() => {
    if (!pollingId) return undefined;
    const controller = new AbortController();
    let timer = null;
    const poll = async () => {
      try {
        const job = await api.getBatchStatus(pollingId, controller.signal);
        if (controller.signal.aborted) return;
        setBatchJob(job);
        loadSubmissions({ quiet: true });
        if (job.status !== 'processing') return;
      } catch (err) {
        if (controller.signal.aborted || isAbortError(err)) return;
        if (err.status === 404) {
          localStorage.removeItem(ACTIVE_BATCH_KEY);
          setBatchJob(null);
          return;
        }
      }
      timer = setTimeout(poll, BATCH_POLL_MS);
    };
    timer = setTimeout(poll, BATCH_POLL_MS);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [pollingId, loadSubmissions]);

  const feedbackMode = generateFeedback ? 'hybrid' : 'none';

  // ── Actions ──────────────────────────────────────────────────────────────────
  const gradeOne = async (sub) => {
    if (gradingId) return;
    setError(null);
    setNotice(null);
    setActiveId(sub.id);
    setGradingId(sub.id);
    try {
      const result = await api.gradeSubmission(sub.id, feedbackMode);
      setRecord(result);
      setNotice({ tone: 'success', text: `Grading completed for ${sub.student_name || 'the student'}: ${formatMark(result.total_score)}/${formatMark(result.max_score)}. Review it, then publish.` });
    } catch (err) {
      setError(err.message || 'Grading failed. Please try again.');
    } finally {
      setGradingId(null);
      loadSubmissions({ quiet: true });
    }
  };

  const startBatch = async (allEligible) => {
    setError(null);
    setNotice(null);
    setBusyAction('batch');
    try {
      const job = await api.batchGradeSubmissions(assessmentId, {
        submissionIds: allEligible ? null : checked,
        allEligible,
        feedbackMode,
      });
      localStorage.setItem(ACTIVE_BATCH_KEY, job.batch_id);
      setBatchJob(job);
      setChecked([]);
      loadSubmissions({ quiet: true });
    } catch (err) {
      setError(err.message || 'The batch could not start.');
    } finally {
      setBusyAction(null);
    }
  };

  const retryBatch = async () => {
    setError(null);
    setBusyAction('batch');
    try {
      setBatchJob(await api.retryBatchFailed(batchJob.batch_id));
      loadSubmissions({ quiet: true });
    } catch (err) {
      setError(err.message || 'Could not retry the failed submissions.');
    } finally {
      setBusyAction(null);
    }
  };

  const doPublish = async (publish) => {
    setBusyAction(publish ? 'publish' : 'unpublish');
    setError(null);
    try {
      if (publish) await api.publishGradingRecord(record.id);
      else await api.unpublishGradingRecord(record.id);
      setNotice({
        tone: 'success',
        text: publish ? 'Result published. The student can now see the marks and feedback.' : 'Result withdrawn. The student no longer sees it; you can edit or grade it again.',
      });
      await loadRecord(record.id);
      await loadSubmissions({ quiet: true });
    } catch (err) {
      setError(err.message || 'The action failed.');
    } finally {
      setBusyAction(null);
      setConfirm(null);
    }
  };

  const questionsOf = (rec) => rec?.question_results || [];

  const startEditing = () => {
    const marks = {};
    questionsOf(record).forEach((q) => q.criterion_breakdown.forEach((c, i) => {
      marks[`${q.question_id}|${i}`] = String(c.awarded_marks);
    }));
    setDraftMarks(marks);
    setMarkErrors({});
    setReason('');
    setEditing(true);
  };

  const saveMarks = async () => {
    const changes = [];
    const errors = {};
    questionsOf(record).forEach((q) => q.criterion_breakdown.forEach((c, i) => {
      const key = `${q.question_id}|${i}`;
      const value = Number(draftMarks[key]);
      if (draftMarks[key] === '' || Number.isNaN(value) || value < 0 || value > c.max_marks) {
        errors[key] = `Between 0 and ${formatMark(c.max_marks)}`;
      } else if (Math.abs(value - c.awarded_marks) > 1e-9) {
        changes.push({ question_id: q.question_id, criterion_index: i, awarded_marks: value });
      }
    }));
    setMarkErrors(errors);
    if (Object.keys(errors).length) return;
    if (!changes.length) {
      setEditing(false);
      return;
    }
    setBusyAction('marks');
    setError(null);
    try {
      setRecord(await api.updateRecordMarks(record.id, changes, reason));
      setEditing(false);
      setNotice({ tone: 'success', text: `${changes.length} ${changes.length === 1 ? 'mark' : 'marks'} updated.` });
      loadSubmissions({ quiet: true });
    } catch (err) {
      setError(err.message || 'Could not save the marks.');
    } finally {
      setBusyAction(null);
    }
  };

  const copyId = (id) => {
    navigator.clipboard?.writeText(id).then(
      () => setNotice({ tone: 'info', text: 'Submission ID copied. Name a scanned copy <submission-id>.pdf to grade it from a ZIP.' }),
      () => {},
    );
  };

  // ── Derived ──────────────────────────────────────────────────────────────────
  const counts = useMemo(() => {
    const c = { total: submissions.length, waiting: 0, review: 0, published: 0, failed: 0 };
    submissions.forEach((s) => {
      if (s.submission_status === 'submitted' || s.submission_status === 'queued') c.waiting += 1;
      if (s.submission_status === 'graded') c.review += 1;
      if (s.submission_status === 'published') c.published += 1;
      if (s.submission_status.endsWith('failed')) c.failed += 1;
    });
    return c;
  }, [submissions]);
  const eligibleCount = submissions.filter((s) => ELIGIBLE_FOR_ALL.has(s.submission_status)).length;
  const checkable = submissions.filter((s) => GRADABLE.has(s.submission_status));
  const allChecked = checkable.length > 0 && checkable.every((s) => checked.includes(s.id));
  const batchRunning = batchJob?.status === 'processing';
  const batchDone = batchJob ? batchJob.completed + batchJob.failed + batchJob.skipped : 0;
  const batchPct = batchJob?.total_files ? Math.round((batchDone / batchJob.total_files) * 100) : 0;

  // ── Render ───────────────────────────────────────────────────────────────────
  if (assessmentsError) return <Alert tone="danger">Could not load assessments: {assessmentsError}</Alert>;
  if (!assessments.length) {
    return (
      <div>
        <PageHeader title="Student submissions" />
        {assessmentsLoading ? <LoadingRow>Loading assessments…</LoadingRow> : (
          <EmptyState
            icon={ClipboardList}
            title="Create an assessment first"
            action={<button type="button" className="btn btn-primary" onClick={() => onGoTo?.('assessments')}>Create an assessment</button>}
          >
            Students submit answers to an active assessment; they appear here for grading.
          </EmptyState>
        )}
      </div>
    );
  }

  const renderBatch = () => batchJob && (
    <section className="card">
      <CardHeader
        title={`Batch grading: ${batchJob.assessment_title}`}
        description={batchRunning
          ? (batchJob.queue_position > 0 ? `Waiting: ${batchJob.queue_position} batch(es) ahead` : `Grading ${batchDone} of ${batchJob.total_files}…`)
          : `Finished${batchJob.completed_at ? ` ${formatDateTime(batchJob.completed_at)}` : ''}`}
        actions={
          <>
            {batchRunning ? <StatusBadge status="processing">Running</StatusBadge> : <StatusBadge status={batchJob.failed ? 'failed' : 'ready'}>{batchJob.failed ? `${batchJob.failed} failed` : 'All done'}</StatusBadge>}
            {!batchRunning && batchJob.failed > 0 && (
              <button type="button" className="btn btn-secondary btn-sm" onClick={retryBatch} disabled={busyAction === 'batch'}>
                <RotateCcw size={15} aria-hidden="true" /> Retry failed
              </button>
            )}
            {!batchRunning && (
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => { localStorage.removeItem(ACTIVE_BATCH_KEY); setBatchJob(null); }}>
                Dismiss
              </button>
            )}
          </>
        }
      />
      <div style={{ marginBottom: 14 }}>
        <div className="score-bar-label"><span>{batchDone} of {batchJob.total_files} processed</span><span>{batchPct}%</span></div>
        <ProgressBar value={batchPct} tone={batchJob.status === 'failed' ? 'fail' : undefined} label="Batch progress" />
      </div>
      <div className="stat-grid">
        <StatTile label="Submissions" value={batchJob.total_files} />
        <StatTile label="Graded" value={batchJob.completed} tone="pass" />
        <StatTile label="Failed" value={batchJob.failed} tone={batchJob.failed ? 'fail' : undefined} />
        <StatTile label="Skipped" value={batchJob.skipped} tone={batchJob.skipped ? 'warn' : undefined} />
        <StatTile label="Pending" value={batchJob.pending} />
      </div>
      {batchJob.results.some((r) => r.status !== 'completed') && (
        <ul className="stack" style={{ gap: 6, marginTop: 14, fontSize: 14 }}>
          {batchJob.results.filter((r) => r.status !== 'completed').map((r, i) => (
            <li key={i}><strong>{r.student_name || r.filename}</strong>: <span className="muted">{r.error_message}</span></li>
          ))}
        </ul>
      )}
    </section>
  );

  const renderList = () => (
    <aside className="card list-card" aria-label="Submissions">
      <div className="list-card-head">
        <div className="flex-between">
          <h2 className="card-title">Submissions</h2>
          <span className="badge badge-neutral">{counts.total}</span>
        </div>
        <p className="card-description">
          {counts.waiting} awaiting grading · {counts.review} to review · {counts.published} published{counts.failed ? ` · ${counts.failed} failed` : ''}
        </p>
        {submissions.length > 0 && (
          <div className="flex-between" style={{ gap: 8, minHeight: 34, marginTop: 8 }}>
            <label className="row" style={{ gap: 8, fontSize: 13.5, color: 'var(--ink-2)', cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={allChecked}
                disabled={!checkable.length || batchRunning}
                onChange={() => setChecked(allChecked ? [] : checkable.map((s) => s.id))}
              />
              {checked.length ? `${checked.length} selected` : 'Select all'}
            </label>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={!checked.length || batchRunning || busyAction === 'batch'}
              onClick={() => startBatch(false)}
            >
              <Sparkles size={15} aria-hidden="true" /> Grade selected
            </button>
          </div>
        )}
      </div>
      <div className="list-scroll">
        {loading && !submissions.length ? (
          <LoadingRow>Loading submissions…</LoadingRow>
        ) : !submissions.length ? (
          <EmptyState icon={Inbox} title="No submissions yet">Answers students submit to this assessment appear here.</EmptyState>
        ) : submissions.map((sub) => {
          const view = statusOf(sub);
          const hasScore = sub.total_score != null;
          const pct = hasScore ? sub.percentage ?? percentOf(sub.total_score, sub.max_score) : null;
          return (
            <div key={sub.id} className={`record-row${activeId === sub.id ? ' selected' : ''}`}>
              <input
                type="checkbox"
                aria-label={`Select ${sub.student_name}`}
                checked={checked.includes(sub.id)}
                disabled={!GRADABLE.has(sub.submission_status) || batchRunning}
                onChange={() => setChecked((prev) => (prev.includes(sub.id) ? prev.filter((x) => x !== sub.id) : [...prev, sub.id]))}
              />
              <button type="button" className="record-open" onClick={() => setActiveId(sub.id)} aria-current={activeId === sub.id ? 'true' : undefined}>
                <span className={`record-status ${view.band}`} title={view.label}>
                  {gradingId === sub.id ? <Loader2 size={17} className="spin" aria-hidden="true" /> : <StatusIcon status={sub.submission_status} />}
                </span>
                <span className="record-text">
                  <span className="record-name">{sub.student_name || 'Student'}</span>
                  <span className="record-meta">
                    {gradingId === sub.id ? 'Being graded…' : view.label}
                    {sub.requires_teacher_review && sub.submission_status === 'graded' ? ' · flagged' : ''}
                  </span>
                </span>
                {hasScore && (
                  <span className={`record-score score-${scoreBand(pct)}`}>{formatMark(sub.total_score)}/{formatMark(sub.max_score)}</span>
                )}
              </button>
            </div>
          );
        })}
      </div>
    </aside>
  );

  const renderMarkEditor = () => (
    <section className="detail-section">
      <h3 className="section-title">Edit marks</h3>
      <p className="criterion-reason" style={{ marginBottom: 12 }}>
        Each criterion's mark must lie between 0 and its maximum. Question and total marks are recalculated; every change is recorded.
      </p>
      {questionsOf(record).map((q) => (
        <div key={q.question_id} style={{ marginBottom: 14 }}>
          <strong>Question {q.question_order}</strong> <span className="muted">(max {formatMark(q.max_marks)})</span>
          {q.criterion_breakdown.map((c, i) => {
            const key = `${q.question_id}|${i}`;
            return (
              <div key={key} className="flex-between" style={{ gap: 12, marginTop: 8 }}>
                <label htmlFor={`mark-${key}`} style={{ flex: 1, fontSize: 14 }}>{c.criterion_name}</label>
                <input
                  id={`mark-${key}`}
                  type="number"
                  className="form-input"
                  style={{ width: 96 }}
                  min={0}
                  max={c.max_marks}
                  step={0.25}
                  value={draftMarks[key] ?? ''}
                  onChange={(e) => setDraftMarks((m) => ({ ...m, [key]: e.target.value }))}
                  aria-invalid={markErrors[key] ? 'true' : undefined}
                />
                <span className="muted" style={{ width: 56, fontSize: 14 }}>/ {formatMark(c.max_marks)}</span>
                {markErrors[key] && <span className="form-error" role="alert">{markErrors[key]}</span>}
              </div>
            );
          })}
        </div>
      ))}
      <div className="form-group">
        <label className="form-label" htmlFor="mark-reason">Reason (optional, kept with the change)</label>
        <input id="mark-reason" className="form-input" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
      </div>
      <div className="row">
        <button type="button" className="btn btn-primary" onClick={saveMarks} disabled={busyAction === 'marks'}>
          {busyAction === 'marks' ? <span className="spinner" aria-hidden="true" /> : null} Save marks
        </button>
        <button type="button" className="btn btn-secondary" onClick={() => setEditing(false)} disabled={busyAction === 'marks'}>Cancel</button>
      </div>
    </section>
  );

  const renderDetail = () => {
    if (!active) {
      return (
        <section className="card">
          <EmptyState icon={PenLine} title="Open a submission">
            Choose a student to grade their submitted answer sheet. Grading reads the stored file on the server: nothing to download or upload.
          </EmptyState>
        </section>
      );
    }
    const status = active.submission_status;
    const view = statusOf(active);
    const isGrading = gradingId === active.id || status === 'grading';
    const canGrade = GRADABLE.has(status) && !gradingId && !batchRunning;
    const published = status === 'published';
    const graded = status === 'graded' && record;

    return (
      <section className="card detail-card" aria-live="polite">
        <div className="detail-head">
          <div style={{ minWidth: 0 }}>
            <h2 className="detail-title">{active.student_name || 'Student'}</h2>
            <p className="detail-sub">
              {active.student_email} · {active.file_type || 'Answer'} submitted {formatDateTime(active.submitted_at)}
            </p>
            <button type="button" className="btn btn-ghost btn-sm" style={{ paddingLeft: 0 }} onClick={() => copyId(active.id)} title="Copy submission ID">
              <Copy size={14} aria-hidden="true" /> <code>{active.id.slice(0, 8)}…</code>
            </button>
          </div>
          <div className="row">
            <StatusBadge status={view.badge}>{isGrading ? 'Being graded' : view.label}</StatusBadge>
            {!published && (
              <button
                type="button"
                className={`btn ${record ? 'btn-secondary' : 'btn-primary'} btn-sm`}
                disabled={!canGrade}
                onClick={() => (record ? setConfirm('regrade') : gradeOne(active))}
              >
                {isGrading ? <span className="spinner" aria-hidden="true" /> : <PenLine size={15} aria-hidden="true" />}
                {isGrading ? 'Grading…' : status.endsWith('failed') ? 'Retry grading' : record ? 'Grade again' : 'Grade'}
              </button>
            )}
            {graded && !editing && (
              <>
                <button type="button" className="btn btn-secondary btn-sm" onClick={startEditing} disabled={!!busyAction}>Edit marks</button>
                <button type="button" className="btn btn-primary btn-sm" onClick={() => setConfirm('publish')} disabled={!!busyAction}>
                  <Send size={15} aria-hidden="true" /> Publish
                </button>
              </>
            )}
            {published && record && (
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => setConfirm('unpublish')} disabled={!!busyAction}>
                <EyeOff size={15} aria-hidden="true" /> Unpublish
              </button>
            )}
          </div>
        </div>
        <div className="detail-body">
          {isGrading && (
            <Alert tone="info" title={`Grading… ${elapsed} s`}>
              Reading the submitted file, finding each question's answer, retrieving reference passages and scoring every criterion. A three-question paper usually takes one to three minutes.
            </Alert>
          )}
          {status === 'queued' && <Alert tone="info">Queued in a batch; it will be graded shortly.</Alert>}
          {active.grading_error && status.endsWith('failed') && (
            <Alert tone="danger" title={view.label}>{active.grading_error}</Alert>
          )}
          {published && <Alert tone="success">Published {formatDateTime(active.published_at)}. The student can see these marks and feedback.</Alert>}
          {recordLoading && <LoadingRow>Loading the result…</LoadingRow>}
          {record && !recordLoading && (editing ? renderMarkEditor() : <GradeDetail result={record} />)}
          {!record && !recordLoading && !isGrading && !status.endsWith('failed') && status !== 'queued' && (
            <EmptyState icon={PenLine} title="Not graded yet">Click Grade to evaluate this answer sheet against the rubric and your reference material.</EmptyState>
          )}
        </div>
      </section>
    );
  };

  return (
    <div>
      <PageHeader
        title="Student submissions"
        subtitle="Grade students' submitted answer sheets in one click, review the marks, then publish them to the student."
        actions={
          <>
            <button type="button" className="btn btn-secondary" onClick={() => loadSubmissions()} disabled={loading}>
              <RefreshCw size={16} className={loading ? 'spin' : undefined} aria-hidden="true" /> Refresh
            </button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => startBatch(true)}
              disabled={!eligibleCount || batchRunning || busyAction === 'batch' || !!gradingId}
              title="Grade every submission that has not been graded yet, or whose grading failed"
            >
              <Sparkles size={16} aria-hidden="true" /> Grade all ungraded ({eligibleCount})
            </button>
          </>
        }
      />

      {error && <Alert tone="danger">{error}</Alert>}
      {notice && <Alert tone={notice.tone}>{notice.text}</Alert>}

      <section className="card">
        <div className="row" style={{ justifyContent: 'space-between', gap: 16 }}>
          <div className="form-group" style={{ flex: 1, minWidth: 260, marginBottom: 0 }}>
            <label className="form-label" htmlFor="submissions-assessment">Assessment</label>
            <select
              id="submissions-assessment"
              className="form-select"
              value={assessmentId}
              onChange={(e) => onSelectAssessment(e.target.value)}
              disabled={!!gradingId || batchRunning}
            >
              {assessments.map((a) => (
                <option key={a.id} value={a.id}>{a.title} ({formatMark(a.total_marks)} marks{a.status !== 'active' ? ', draft' : ''})</option>
              ))}
            </select>
          </div>
          <Switch
            id="submissions-feedback-toggle"
            checked={generateFeedback}
            onChange={setGenerateFeedback}
            disabled={!!gradingId || batchRunning}
            title="Write feedback"
            description={generateFeedback ? 'Marks plus written feedback' : 'Marks only, faster'}
          />
        </div>
        {selectedAssessment && selectedAssessment.status !== 'active' && (
          <p className="form-hint" style={{ marginTop: 10 }}>This assessment is a draft: students cannot submit to it until it is active.</p>
        )}
      </section>

      {renderBatch()}

      <div className="split">
        {renderList()}
        {renderDetail()}
      </div>

      {confirm === 'publish' && (
        <ConfirmModal
          title="Publish this result?"
          icon={Send}
          confirmLabel="Publish"
          busyLabel="Publishing…"
          busy={busyAction === 'publish'}
          onConfirm={() => doPublish(true)}
          onCancel={() => setConfirm(null)}
        >
          <p>{active?.student_name} will see <strong>{formatMark(record?.total_score)}/{formatMark(record?.max_score)}</strong> with the question-wise feedback.</p>
        </ConfirmModal>
      )}
      {confirm === 'unpublish' && (
        <ConfirmModal
          title="Withdraw this published result?"
          icon={EyeOff}
          confirmLabel="Unpublish"
          busyLabel="Withdrawing…"
          busy={busyAction === 'unpublish'}
          onConfirm={() => doPublish(false)}
          onCancel={() => setConfirm(null)}
        >
          <p>The student will no longer see these marks until you publish again.</p>
        </ConfirmModal>
      )}
      {confirm === 'regrade' && (
        <ConfirmModal
          title="Grade this submission again?"
          icon={RotateCcw}
          confirmLabel="Grade again"
          busyLabel="Grading…"
          onConfirm={() => { setConfirm(null); gradeOne(active); }}
          onCancel={() => setConfirm(null)}
        >
          <p>The current draft result, including any marks you edited, is replaced by the new grading.</p>
        </ConfirmModal>
      )}
    </div>
  );
}
