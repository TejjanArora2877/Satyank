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
  School,
  Send,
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
  formatDateTime,
  formatMark,
  percentOf,
  scoreBand,
} from './ui';

const MODES = [
  { value: 'text', label: 'Paste text', icon: Type },
  { value: 'file', label: 'Upload a file', icon: FileText },
  { value: 'batch', label: 'ZIP batch', icon: FileArchive },
];
// Shown only once Google Classroom or Microsoft Teams is connected
const SCHOOL_MODE = { value: 'school', label: 'From Classroom / Teams', icon: School };
const PROVIDER_NAMES = { classroom: 'Google Classroom', teams: 'Microsoft Teams' };
const isBatchMode = (mode) => mode === 'batch' || mode === 'school';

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

  // From Classroom / Teams
  const [schoolConnections, setSchoolConnections] = useState([]); // connected ones only
  const [schoolProvider, setSchoolProvider] = useState('');
  const [schoolClasses, setSchoolClasses] = useState(null);
  const [schoolClassId, setSchoolClassId] = useState('');
  const [schoolAssignments, setSchoolAssignments] = useState(null);
  const [schoolAssignmentId, setSchoolAssignmentId] = useState('');
  const [schoolListError, setSchoolListError] = useState(null);
  const [regradeAll, setRegradeAll] = useState(false);
  const [importReport, setImportReport] = useState(null);

  // Send grades back
  const [includeReview, setIncludeReview] = useState(false);
  const [sendingGrades, setSendingGrades] = useState(false);
  const [sendReport, setSendReport] = useState(null);
  const [sendError, setSendError] = useState(null);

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
          setInputMode(job.source ? 'school' : 'batch');
          setBatchPolling(true);
        }
      } catch (err) {
        if (err.status === 404) localStorage.removeItem(ACTIVE_BATCH_KEY);
      }
    };
    restoreBatch();
    return () => controller.abort();
  }, []);

  // Which school platforms are connected (the source appears only if one is)
  useEffect(() => {
    const controller = new AbortController();
    api.getConnections(controller.signal)
      .then((res) => {
        const connected = (res.connectors || []).filter((c) => c.connected);
        setSchoolConnections(connected);
        setSchoolProvider((p) => p || connected[0]?.provider || '');
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  // Classes of the chosen platform, then the assignments of the chosen class
  const loadSchoolClasses = inputMode === 'school' && schoolProvider;
  useEffect(() => {
    if (!loadSchoolClasses) return undefined;
    const controller = new AbortController();
    setSchoolClasses(null);
    setSchoolClassId('');
    setSchoolListError(null);
    api.getSchoolClasses(schoolProvider, controller.signal)
      .then((res) => {
        setSchoolClasses(res.classes || []);
        if (res.classes?.length === 1) setSchoolClassId(res.classes[0].id);
      })
      .catch((err) => {
        if (!isAbortError(err)) setSchoolListError(err.message || 'Could not load your classes.');
      });
    return () => controller.abort();
  }, [loadSchoolClasses, schoolProvider]);

  useEffect(() => {
    setSchoolAssignments(null);
    setSchoolAssignmentId('');
    if (!schoolProvider || !schoolClassId) return undefined;
    const controller = new AbortController();
    api.getSchoolAssignments(schoolProvider, schoolClassId, controller.signal)
      .then((res) => setSchoolAssignments(res.assignments || []))
      .catch((err) => {
        if (!isAbortError(err)) setSchoolListError(err.message || 'Could not load the assignments.');
      });
    return () => controller.abort();
  }, [schoolProvider, schoolClassId]);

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

  const handleSchoolImport = async (e) => {
    e.preventDefault();
    setError(null);
    setImportReport(null);
    if (!selectedAssessmentId) {
      setError('Choose an assessment first.');
      return;
    }
    if (!schoolClassId || !schoolAssignmentId) {
      setError('Choose the class and the assignment to import.');
      return;
    }
    try {
      setGrading(true);
      setGradingStage(`Downloading the turned-in answers from ${PROVIDER_NAMES[schoolProvider]}…`);
      const res = await api.importSchoolSubmissions(schoolProvider, {
        assessment_id: selectedAssessmentId,
        class_id: schoolClassId,
        class_name: schoolClasses?.find((c) => c.id === schoolClassId)?.name || null,
        assignment_id: schoolAssignmentId,
        feedback_mode: generateFeedback ? 'hybrid' : 'none',
        regrade_all: regradeAll,
      });
      localStorage.setItem(ACTIVE_BATCH_KEY, res.batch.batch_id);
      setImportReport(res);
      setSendReport(null);
      setBatchJob(res.batch);
      setBatchPolling(true);
    } catch (err) {
      setError(err.message || 'The answers could not be imported. Try again.');
    } finally {
      setGrading(false);
      setGradingStage('');
    }
  };

  const handleSendGrades = async () => {
    setSendError(null);
    setSendReport(null);
    try {
      setSendingGrades(true);
      const res = await api.sendGradesToSchool(batchJob.batch_id, includeReview);
      setSendReport(res);
      if (res.grades_sent_at) setBatchJob((job) => ({ ...job, grades_sent_at: res.grades_sent_at }));
    } catch (err) {
      setSendError(err.message || 'The grades could not be sent. Try again.');
    } finally {
      setSendingGrades(false);
    }
  };

  const resetBatch = () => {
    localStorage.removeItem(ACTIVE_BATCH_KEY);
    setBatchJob(null);
    setBatchZipFile(null);
    setSelectedBatchFile(null);
    setImportReport(null);
    setSendReport(null);
    setSendError(null);
    setIncludeReview(false);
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
        subtitle={schoolConnections.length > 0
          ? 'Grade one answer, a ZIP of up to 50 answers, or the answers turned in to a Classroom or Teams assignment.'
          : 'Grade one answer, or a ZIP of up to 50 answers, against an assessment’s rubric.'}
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
                  options={schoolConnections.length > 0 ? [...MODES, SCHOOL_MODE] : MODES}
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

              {!isBatchMode(inputMode) && (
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

              {inputMode === 'school' && !batchJob && (
                <form onSubmit={handleSchoolImport}>
                  {schoolListError && <Alert tone="danger">{schoolListError}</Alert>}
                  <div className="form-row-3">
                    {schoolConnections.length > 1 && (
                      <div className="form-group">
                        <label className="form-label" htmlFor="school-provider">Platform</label>
                        <select id="school-provider" className="form-select" value={schoolProvider}
                          onChange={(e) => setSchoolProvider(e.target.value)} disabled={grading}>
                          {schoolConnections.map((c) => (
                            <option key={c.provider} value={c.provider}>{PROVIDER_NAMES[c.provider]}</option>
                          ))}
                        </select>
                      </div>
                    )}
                    <div className="form-group">
                      <label className="form-label" htmlFor="school-class">Class</label>
                      <select id="school-class" className="form-select" value={schoolClassId}
                        onChange={(e) => setSchoolClassId(e.target.value)}
                        disabled={grading || !schoolClasses || schoolClasses.length === 0}>
                        <option value="">
                          {!schoolClasses ? 'Loading classes…' : schoolClasses.length === 0 ? 'No classes found' : 'Choose a class'}
                        </option>
                        {(schoolClasses || []).map((c) => (
                          <option key={c.id} value={c.id}>{c.name}{c.section ? ` · ${c.section}` : ''}</option>
                        ))}
                      </select>
                    </div>
                    <div className="form-group">
                      <label className="form-label" htmlFor="school-assignment">Assignment</label>
                      <select id="school-assignment" className="form-select" value={schoolAssignmentId}
                        onChange={(e) => setSchoolAssignmentId(e.target.value)}
                        disabled={grading || !schoolAssignments || schoolAssignments.length === 0}>
                        <option value="">
                          {!schoolClassId ? 'Choose a class first'
                            : !schoolAssignments ? 'Loading assignments…'
                              : schoolAssignments.length === 0 ? 'No assignments found' : 'Choose an assignment'}
                        </option>
                        {(schoolAssignments || []).map((a) => (
                          <option key={a.id} value={a.id}>
                            {a.title}{a.max_points ? ` (${formatMark(a.max_points)} points)` : ''}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                  {(() => {
                    const chosen = schoolAssignments?.find((a) => a.id === schoolAssignmentId);
                    return chosen && !chosen.can_send_grades ? (
                      <Alert tone="info">
                        You can grade this assignment, but not send the grades back: {chosen.send_grades_note}
                      </Alert>
                    ) : null;
                  })()}
                  <label className="check-row">
                    <input type="checkbox" checked={regradeAll} onChange={(e) => setRegradeAll(e.target.checked)} disabled={grading} />
                    Grade again answers that were already imported
                  </label>
                  <p className="form-hint">
                    Satyank grades each student’s turned-in PDF, Word or text files, and Google Docs as Word files.
                    Students who changed nothing since the last import are skipped unless you tick the box.
                  </p>
                  <div className="submit-row">
                    <button type="submit" className="btn btn-primary"
                      disabled={grading || !selectedAssessmentId || !schoolAssignmentId}>
                      {grading ? <span className="spinner" aria-hidden="true" /> : <Sparkles size={16} aria-hidden="true" />}
                      {grading ? 'Importing…' : 'Import and grade answers'}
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
                      hint="Up to 50 files and 50 MB unpacked. PDF, DOCX and TXT inside; system files such as __MACOSX are ignored."
                    />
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

      {isBatchMode(inputMode) && batchJob && (
        <>
          {importReport && importReport.batch.batch_id === batchJob.batch_id && (
            <Alert tone={importReport.not_imported.length ? 'warning' : 'success'}
              title={`Imported ${importReport.imported} ${importReport.imported === 1 ? 'answer' : 'answers'}`
                + (importReport.already_graded ? `, skipped ${importReport.already_graded} already imported` : '')}>
              {importReport.not_imported.length > 0 && (
                <ul className="note-list">
                  {importReport.not_imported.map((n, i) => <li key={i}><strong>{n.student}:</strong> {n.reason}</li>)}
                </ul>
              )}
            </Alert>
          )}
          <section className="card">
            <CardHeader
              title={batchJob.assessment_title}
              description={batchJob.source
                ? `${PROVIDER_NAMES[batchJob.source]}: ${[batchJob.external_assignment?.class_name, batchJob.external_assignment?.title].filter(Boolean).join(', ')}`
                : `Batch ${batchJob.batch_id.slice(0, 8)}`}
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
                        onClick={resetBatch}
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
              <StatTile label="Skipped (empty)" value={batchJob.skipped} tone={batchJob.skipped ? 'warn' : undefined} />
              <StatTile label="Failed" value={batchJob.failed} tone={batchJob.failed ? 'fail' : undefined} />
              <StatTile
                label="Time taken"
                value={batchJob.total_duration_s != null ? `${batchJob.total_duration_s.toFixed(1)} s` : '–'}
              />
            </div>
            {batchJob.source && batchJob.status !== 'processing' && (
              <SendGradesPanel
                batchJob={batchJob}
                includeReview={includeReview}
                onIncludeReview={setIncludeReview}
                sending={sendingGrades}
                report={sendReport}
                error={sendError}
                onSend={handleSendGrades}
              />
            )}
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
                            <span className="record-name">{item.filename}</span>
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

function SendGradesPanel({ batchJob, includeReview, onIncludeReview, sending, report, error, onSend }) {
  const platform = PROVIDER_NAMES[batchJob.source] || 'the school platform';
  const short = batchJob.source === 'teams' ? 'Teams' : 'Classroom';
  const needsReview = batchJob.results.filter((r) => r.status === 'completed' && r.requires_teacher_review).length;
  const maxPoints = batchJob.external_assignment?.max_points;
  return (
    <div className="inset" style={{ marginTop: 16 }}>
      <div className="row" style={{ justifyContent: 'space-between', gap: 12 }}>
        <div style={{ minWidth: 0 }}>
          <div className="card-title">Send grades to {short}</div>
          <p className="card-description">
            Each grade is the percentage scored{maxPoints ? `, out of the assignment’s ${formatMark(maxPoints)} points` : ''}.
            {batchJob.source === 'classroom'
              ? ' They arrive as draft grades; students see them when you return the work in Classroom.'
              : ' Students see them when you return the work in Teams.'}
            {batchJob.grades_sent_at && ` Last sent ${formatDateTime(batchJob.grades_sent_at)}.`}
          </p>
        </div>
        <button type="button" className="btn btn-primary btn-sm" onClick={onSend} disabled={sending}>
          {sending ? <span className="spinner" aria-hidden="true" /> : <Send size={15} aria-hidden="true" />}
          {sending ? 'Sending…' : batchJob.grades_sent_at ? 'Send grades again' : 'Send grades'}
        </button>
      </div>
      {needsReview > 0 && (
        <label className="check-row" style={{ marginTop: 10 }}>
          <input type="checkbox" checked={includeReview} onChange={(e) => onIncludeReview(e.target.checked)} disabled={sending} />
          Also send the {needsReview} {needsReview === 1 ? 'grade' : 'grades'} marked Needs review
        </label>
      )}
      {error && <Alert tone="danger">{error}</Alert>}
      {report && (
        <Alert tone={report.not_sent.length ? 'warning' : 'success'}
          title={`Sent ${report.sent} ${report.sent === 1 ? 'grade' : 'grades'} to ${platform}`}>
          {report.not_sent.length > 0 && (
            <ul className="note-list">
              {report.not_sent.map((n, i) => <li key={i}><strong>{n.student}:</strong> {n.reason}</li>)}
            </ul>
          )}
        </Alert>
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
