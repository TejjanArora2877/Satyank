import React, { useState, useEffect } from 'react';
import {
  ChevronRight,
  CircleCheck,
  CircleMinus,
  CircleX,
  ClipboardList,
  Download,
  FileArchive,
  FileText,
  FileUp,
  PenLine,
  RotateCcw,
  Sparkles,
  TriangleAlert,
  Type,
} from 'lucide-react';
import { api, isAbortError } from '../api';
import GradeDetail from './ui/GradeDetail';
import {
  Alert,
  CardHeader,
  EmptyState,
  FileDropzone,
  LoadingRow,
  PageHeader,
  ProgressBar,
  SegmentedControl,
  StageText,
  StatTile,
  StatusBadge,
  Switch,
  formatMark,
  percentOf,
  scoreBand,
} from './ui';

const MODES = [
  { value: 'text', label: 'Paste text', icon: Type },
  { value: 'file', label: 'Upload a file', icon: FileText },
  { value: 'batch', label: 'ZIP batch', icon: FileArchive },
];

// Remembers the batch being watched, so switching tabs or reloading the page doesn't lose it
const ACTIVE_BATCH_KEY = 'satyank.activeBatchId';
const BATCH_POLL_MS = 2000;

export default function GradeSubmissions({
  assessments,
  assessmentsLoading,
  assessmentsError,
  selectedAssessmentId,
  onSelectAssessment,
  onGradingSuccess,
  onGoTo,
}) {
  const [inputMode, setInputMode] = useState('text'); // 'text' | 'file' | 'batch'

  // Single Text mode
  const [studentText, setStudentText] = useState('');

  // Single File mode
  const [studentFile, setStudentFile] = useState(null);

  // Batch ZIP mode
  const [batchZipFile, setBatchZipFile] = useState(null);
  const [batchJob, setBatchJob] = useState(null);
  const [batchPolling, setBatchPolling] = useState(false);
  const [selectedBatchFile, setSelectedBatchFile] = useState(null);

  // Common submission state
  const [generateFeedback, setGenerateFeedback] = useState(true);
  const [grading, setGrading] = useState(false);
  const [gradingStage, setGradingStage] = useState('');
  const [error, setError] = useState(null);

  // Pre-select the first assessment when none (or a deleted one) is selected
  useEffect(() => {
    if (assessments.length === 0) return;
    if (!assessments.some((a) => a.id === selectedAssessmentId)) {
      onSelectAssessment(assessments[0].id);
    }
  }, [assessments, selectedAssessmentId, onSelectAssessment]);

  // Restore the last batch (or the most recent unfinished one) when the tab opens
  useEffect(() => {
    const controller = new AbortController();
    const restoreBatch = async () => {
      try {
        let batchId = localStorage.getItem(ACTIVE_BATCH_KEY);
        if (!batchId) {
          const { batches } = await api.listBatches(1, controller.signal);
          const latest = batches && batches[0];
          if (latest && latest.status === 'processing') batchId = latest.batch_id;
        }
        if (!batchId) return;
        const job = await api.getBatchStatus(batchId, controller.signal);
        if (controller.signal.aborted) return;
        localStorage.setItem(ACTIVE_BATCH_KEY, job.batch_id);
        setBatchJob(job);
        if (job.status === 'processing') {
          setInputMode('batch');
          setBatchPolling(true);
        }
      } catch (err) {
        if (err.status === 404) localStorage.removeItem(ACTIVE_BATCH_KEY);
      }
    };
    restoreBatch();
    return () => controller.abort();
  }, []);

  // Poll batch status: the next request is scheduled only after the previous one
  // returns, so slow responses never overlap or arrive out of order.
  const pollingBatchId = batchPolling && batchJob ? batchJob.batch_id : null;
  useEffect(() => {
    if (!pollingBatchId) return undefined;
    const controller = new AbortController();
    let timer = null;

    const poll = async () => {
      try {
        const updated = await api.getBatchStatus(pollingBatchId, controller.signal);
        if (controller.signal.aborted) return;
        setBatchJob(updated);
        if (updated.status !== 'processing') {
          setBatchPolling(false);
          return;
        }
      } catch (pollErr) {
        if (controller.signal.aborted || isAbortError(pollErr)) return;
        if (pollErr.status === 404) {
          // The batch no longer exists on the server: stop polling
          localStorage.removeItem(ACTIVE_BATCH_KEY);
          setBatchPolling(false);
          setError('This batch is no longer available on the server.');
          return;
        }
        console.error('Batch status poll error:', pollErr);
      }
      timer = setTimeout(poll, BATCH_POLL_MS);
    };

    timer = setTimeout(poll, BATCH_POLL_MS);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [pollingBatchId]);

  const selectedAssessment = assessments.find((a) => a.id === selectedAssessmentId);

  const handleSingleFileChange = (file) => {
    if (file) setStudentFile(file);
  };

  const handleZipFileChange = (file) => {
    if (file) setBatchZipFile(file);
  };

  const handleSingleGrade = async (e) => {
    e.preventDefault();
    setError(null);

    if (!selectedAssessmentId) {
      setError('Choose an assessment first.');
      return;
    }

    if (inputMode === 'text') {
      if (!studentText || !studentText.trim()) {
        setError('Paste the student’s answer before grading.');
        return;
      }
    } else if (inputMode === 'file') {
      if (!studentFile) {
        setError('Choose the student’s answer file (PDF, DOCX or TXT).');
        return;
      }
    }

    try {
      setGrading(true);
      setGradingStage('Checking the answer against the rubric and reference material…');

      const feedbackMode = generateFeedback ? 'hybrid' : 'none';
      let result;
      if (inputMode === 'text') {
        result = await api.gradePastedText(selectedAssessmentId, studentText.trim(), feedbackMode);
      } else {
        setGradingStage('Reading the file and grading it…');
        result = await api.gradeUploadedFile(selectedAssessmentId, studentFile, feedbackMode);
      }

      if (generateFeedback) {
        setGradingStage('Writing feedback…');
      }
      onGradingSuccess(result);
    } catch (err) {
      setError(err.message || 'Grading failed. Try again, or check that the grading engine is running.');
    } finally {
      setGrading(false);
      setGradingStage('');
    }
  };

  const handleBatchSubmit = async (e) => {
    e.preventDefault();
    setError(null);

    if (!selectedAssessmentId) {
      setError('Choose an assessment first.');
      return;
    }

    if (!batchZipFile) {
      setError('Choose a ZIP file of student answers.');
      return;
    }

    if (!batchZipFile.name.toLowerCase().endsWith('.zip')) {
      setError('That file is not a ZIP archive. Choose a .zip file.');
      return;
    }

    try {
      setGrading(true);
      setGradingStage('Uploading the archive and checking its files…');
      const feedbackMode = generateFeedback ? 'hybrid' : 'none';
      const initialJob = await api.gradeBatchZip(selectedAssessmentId, batchZipFile, feedbackMode);
      localStorage.setItem(ACTIVE_BATCH_KEY, initialJob.batch_id);
      setBatchJob(initialJob);
      setBatchPolling(true);
    } catch (err) {
      setError(err.message || 'The batch could not start. Try again.');
    } finally {
      setGrading(false);
      setGradingStage('');
    }
  };

  // Helper calculation for batch progress
  const totalCount = batchJob ? batchJob.total_files : 0;
  const processedCount = batchJob ? (batchJob.completed + batchJob.failed + batchJob.skipped) : 0;
  const progressPercent = totalCount > 0 ? Math.min(100, Math.round((processedCount / totalCount) * 100)) : 0;

  const locked = grading || batchPolling;
  const results = batchJob ? batchJob.results : [];
  const selectedBatchItem =
    results.find((r) => r.filename === selectedBatchFile && r.status === 'completed') ||
    results.find((r) => r.status === 'completed') ||
    null;

  const renderAssessmentPicker = () => {
    if (assessmentsError) {
      return <Alert tone="danger">Could not load assessments: {assessmentsError}</Alert>;
    }
    if (assessments.length === 0 && assessmentsLoading) {
      return <LoadingRow>Loading assessments…</LoadingRow>;
    }
    if (assessments.length === 0) {
      return (
        <EmptyState
          icon={ClipboardList}
          title="Create an assessment first"
          action={
            <button type="button" className="btn btn-primary" onClick={() => onGoTo?.('assessments')}>
              Create an assessment
            </button>
          }
        >
          Answers are graded against an assessment’s model answer and rubric.
        </EmptyState>
      );
    }
    return (
      <>
        <div className="form-group">
          <label className="form-label" htmlFor="select-assessment">Assessment</label>
          <select
            id="select-assessment"
            className="form-select"
            value={selectedAssessmentId}
            onChange={(e) => onSelectAssessment(e.target.value)}
            disabled={locked}
          >
            {assessments.map((a) => (
              <option key={a.id} value={a.id}>
                {a.title} ({formatMark(a.total_marks)} marks, {a.criteria.length} criteria)
              </option>
            ))}
          </select>
        </div>
        {selectedAssessment && (
          <details className="disclosure" style={{ marginBottom: 20 }}>
            <summary>
              <ChevronRight size={15} aria-hidden="true" />
              Question, model answer and rubric
            </summary>
            <div className="disclosure-body stack" style={{ gap: 10 }}>
              <div><strong>Question:</strong> {selectedAssessment.question}</div>
              <div><strong>Model answer:</strong> {selectedAssessment.model_answer}</div>
              <div className="row" style={{ gap: 6 }}>
                {selectedAssessment.criteria.map((c) => (
                  <span key={c.id} className="badge badge-neutral">{c.name}: {formatMark(c.max_marks)}</span>
                ))}
              </div>
            </div>
          </details>
        )}
      </>
    );
  };

  const renderBatchStatus = () => {
    if (batchJob.status === 'processing' && batchJob.queue_position > 0) {
      return <StatusBadge status="queued">Waiting: {batchJob.queue_position} {batchJob.queue_position === 1 ? 'batch' : 'batches'} ahead</StatusBadge>;
    }
    if (batchJob.status === 'processing') {
      return <StatusBadge status="processing">Grading {processedCount} of {totalCount}</StatusBadge>;
    }
    if (batchJob.status === 'completed') {
      return <StatusBadge status="ready">Finished: {batchJob.completed} graded</StatusBadge>;
    }
    return <StatusBadge status="failed">Batch failed</StatusBadge>;
  };

  return (
    <div>
      <PageHeader
        title="Grade answers"
        subtitle="Try the rubric on a pasted or uploaded answer, or grade a ZIP of scanned copies mapped to student submissions."
      />

      {error && <Alert tone="danger">{error}</Alert>}

      {(
        <section className="card">
          {renderAssessmentPicker()}

          {assessments.length > 0 && (
            <>
              <div className="row" style={{ justifyContent: 'space-between', gap: 16, marginBottom: 18 }}>
                <SegmentedControl
                  label="What to grade"
                  options={MODES}
                  value={inputMode}
                  onChange={setInputMode}
                  disabled={locked}
                />
                <Switch
                  id="feedback-mode-toggle"
                  checked={generateFeedback}
                  onChange={setGenerateFeedback}
                  disabled={locked}
                  title="Write feedback"
                  description={generateFeedback ? 'Marks plus written feedback for the student' : 'Marks only, faster'}
                />
              </div>

              {inputMode !== 'batch' && (
                <form onSubmit={handleSingleGrade}>
                  {inputMode === 'text' ? (
                    <div className="form-group">
                      <label className="form-label" htmlFor="student-answer-text">Student’s answer</label>
                      <textarea
                        id="student-answer-text"
                        className="form-textarea"
                        rows="10"
                        placeholder="Paste the answer here."
                        value={studentText}
                        onChange={(e) => setStudentText(e.target.value)}
                        disabled={grading}
                      />
                      <p className="form-hint">
                        Personal details such as emails and student IDs are removed from what is stored.
                      </p>
                    </div>
                  ) : (
                    <div className="form-group">
                      <span className="form-label">Student’s answer file</span>
                      <FileDropzone
                        id="student-file-input"
                        accept=".pdf,.docx,.txt"
                        file={studentFile}
                        onFile={handleSingleFileChange}
                        disabled={grading}
                        icon={FileUp}
                        hint="PDF, DOCX or TXT"
                      />
                    </div>
                  )}

                  <div className="submit-row">
                    <button type="submit" className="btn btn-primary" disabled={grading || !selectedAssessmentId}>
                      {grading ? <span className="spinner" aria-hidden="true" /> : <PenLine size={16} aria-hidden="true" />}
                      {grading ? 'Grading…' : 'Grade answer'}
                    </button>
                    <StageText>{gradingStage}</StageText>
                  </div>
                </form>
              )}

              {inputMode === 'batch' && !batchJob && (
                <form onSubmit={handleBatchSubmit}>
                  <div className="form-group">
                    <span className="form-label">ZIP of student answers</span>
                    <FileDropzone
                      id="batch-zip-input"
                      accept=".zip"
                      file={batchZipFile}
                      onFile={handleZipFileChange}
                      disabled={grading}
                      icon={FileArchive}
                      title="Drop a ZIP file here or browse"
                      hint="Up to 50 files and 50 MB unpacked. A PDF, DOCX or TXT named after a student's submission ID (e.g. 1f0c…e7.pdf, copied from Student submissions) is graded as that submission; other files are graded without a student link."
                    />
                    <p className="form-hint">
                      To grade answers students already submitted, use Student submissions: no ZIP is needed.
                    </p>
                  </div>
                  <div className="submit-row">
                    <button type="submit" className="btn btn-primary" disabled={grading || !batchZipFile || !selectedAssessmentId}>
                      {grading ? <span className="spinner" aria-hidden="true" /> : <Sparkles size={16} aria-hidden="true" />}
                      {grading ? 'Starting…' : 'Grade all answers'}
                    </button>
                    <StageText>{gradingStage}</StageText>
                  </div>
                </form>
              )}
            </>
          )}
        </section>
      )}

      {inputMode === 'batch' && batchJob && (
        <>
          <section className="card">
            <CardHeader
              title={batchJob.assessment_title}
              description={`Batch ${batchJob.batch_id.slice(0, 8)}`}
              actions={
                <>
                  {renderBatchStatus()}
                  {batchJob.status !== 'processing' && (
                    <>
                      <a
                        href={api.getBatchCsvUrl(batchJob.batch_id)}
                        download={`satyank_batch_${batchJob.batch_id}_results.csv`}
                        className="btn btn-secondary btn-sm"
                      >
                        <Download size={15} aria-hidden="true" />
                        Download CSV
                      </a>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        onClick={() => {
                          localStorage.removeItem(ACTIVE_BATCH_KEY);
                          setBatchJob(null);
                          setBatchZipFile(null);
                          setSelectedBatchFile(null);
                        }}
                      >
                        <RotateCcw size={15} aria-hidden="true" />
                        Grade another batch
                      </button>
                    </>
                  )}
                </>
              }
            />
            <div style={{ marginBottom: 14 }}>
              <div className="score-bar-label">
                <span>{processedCount} of {totalCount} files processed</span>
                <span>{progressPercent}%</span>
              </div>
              <ProgressBar
                value={progressPercent}
                tone={batchJob.status === 'failed' ? 'fail' : undefined}
                label="Batch progress"
              />
            </div>
            <div className="stat-grid">
              <StatTile label="Files" value={batchJob.total_files} />
              <StatTile label="Graded" value={batchJob.completed} tone="pass" />
              <StatTile label="Skipped" value={batchJob.skipped} tone={batchJob.skipped ? 'warn' : undefined} />
              <StatTile label="Failed" value={batchJob.failed} tone={batchJob.failed ? 'fail' : undefined} />
              <StatTile
                label="Time taken"
                value={batchJob.total_duration_s != null ? `${batchJob.total_duration_s.toFixed(1)} s` : '–'}
              />
            </div>
          </section>

          <div className="split">
            <aside className="card list-card" aria-label="Files in this batch">
              <div className="list-card-head">
                <h2 className="card-title">Answers</h2>
                <p className="card-description">{results.length} of {batchJob.total_files} processed</p>
              </div>
              <div className="list-scroll">
                {results.length === 0 ? (
                  <LoadingRow>
                    {batchJob.status === 'processing'
                      ? (batchJob.queue_position > 0 ? 'Waiting for the batch ahead to finish…' : 'Grading the first file…')
                      : 'No files were processed.'}
                  </LoadingRow>
                ) : (
                  results.map((item, idx) => {
                    const done = item.status === 'completed';
                    const pct = done ? item.percentage ?? percentOf(item.total_score, item.max_score) : null;
                    const band = done ? (item.requires_teacher_review ? 'warn' : 'pass') : item.status === 'failed' ? 'fail' : 'warn';
                    const isSel = done && selectedBatchItem?.filename === item.filename;
                    return (
                      <div key={idx} className={`record-row${isSel ? ' selected' : ''}`}>
                        <button
                          type="button"
                          className="record-open"
                          disabled={!done}
                          onClick={() => setSelectedBatchFile(item.filename)}
                          aria-current={isSel ? 'true' : undefined}
                          style={{ cursor: done ? 'pointer' : 'default' }}
                        >
                          <span className={`record-status ${band}`}>
                            <StatusIcon item={item} />
                          </span>
                          <span className="record-text">
                            <span className="record-name">{item.student_name ? `${item.student_name} · ${item.filename}` : item.filename}</span>
                            <span className="record-meta">
                              {done
                                ? item.requires_teacher_review ? 'Needs review' : 'Graded'
                                : item.error_message || (item.status === 'skipped' ? 'Skipped: no answer found' : 'Failed')}
                            </span>
                          </span>
                          {done && (
                            <span className={`record-score score-${scoreBand(pct)}`}>
                              {formatMark(item.total_score)}/{formatMark(item.max_score)}
                            </span>
                          )}
                        </button>
                      </div>
                    );
                  })
                )}
              </div>
            </aside>

            <section className="card detail-card" aria-live="polite">
              {selectedBatchItem ? (
                <>
                  <div className="detail-head">
                    <div style={{ minWidth: 0 }}>
                      <h2 className="detail-title">{selectedBatchItem.filename}</h2>
                      <p className="detail-sub">
                        {batchJob.assessment_title}
                        {selectedBatchItem.duration_s != null && `, graded in ${selectedBatchItem.duration_s.toFixed(1)} s`}
                      </p>
                    </div>
                  </div>
                  <div className="detail-body">
                    {selectedBatchItem.student_text_preview && (
                      <details className="disclosure" style={{ marginBottom: 18 }}>
                        <summary>
                          <ChevronRight size={15} aria-hidden="true" />
                          Start of the answer
                        </summary>
                        <div className="disclosure-body answer-text">{selectedBatchItem.student_text_preview}…</div>
                      </details>
                    )}
                    <GradeDetail result={selectedBatchItem} showOverall={false} />
                  </div>
                </>
              ) : (
                <EmptyState icon={FileText} title="No graded answer yet">
                  Each answer appears here as soon as it is graded. Open one from the list to see its marks.
                </EmptyState>
              )}
            </section>
          </div>
        </>
      )}
    </div>
  );
}

function StatusIcon({ item }) {
  const props = { size: 17, 'aria-hidden': true };
  if (item.status === 'completed') {
    return item.requires_teacher_review ? <TriangleAlert {...props} /> : <CircleCheck {...props} />;
  }
  if (item.status === 'failed') return <CircleX {...props} />;
  return <CircleMinus {...props} />;
}
