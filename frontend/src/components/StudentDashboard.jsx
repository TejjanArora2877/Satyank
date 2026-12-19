import React, { useEffect, useState } from 'react';
import { api } from '../api';
import BrandLogo from './BrandLogo';
import GradeDetail from './ui/GradeDetail';
import {
  LayoutDashboard,
  ClipboardCheck,
  Trophy,
  LogOut,
  Menu,
  FileText,
  Upload,
  ChevronRight,
  CheckCircle2,
  Clock3,
  Trash2,
} from 'lucide-react';

export default function StudentDashboard({ user, onLogout }) {
  const [assessments, setAssessments] = useState([]);
  const [records, setRecords] = useState([]);
  const [submissions, setSubmissions] = useState([]);
  const [answer, setAnswer] = useState('');
  const [answerFile, setAnswerFile] = useState(null);
  const [selectedAssessment, setSelectedAssessment] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [activeSection, setActiveSection] = useState('dashboard');
  const [notice, setNotice] = useState(null);
  const [openResult, setOpenResult] = useState(null);
  const [openingId, setOpeningId] = useState(null);

  const viewResult = async (recordId) => {
    if (openResult?.id === recordId) {
      setOpenResult(null);
      return;
    }
    setOpeningId(recordId);
    try {
      setOpenResult(await api.getGradingRecord(recordId));
    } catch (err) {
      setNotice({ tone: 'danger', text: err.message || 'Could not open this result.' });
    } finally {
      setOpeningId(null);
    }
  };

  const loadDashboard = async () => {
    try {
      const [assessmentData, recordData, submissionData] = await Promise.all([
        api.getAssessments(),
        api.fetchGradingRecordSummaries({ limit: 25 }),
        api.getSubmissions(),
      ]);
      const available = (assessmentData.assessments || []).filter((item) => item.status === 'active');
      setAssessments(available);
      setSelectedAssessment((current) => current || available[0]?.id || '');
      setRecords(recordData.items || []);
      setSubmissions(submissionData.submissions || []);
      setNotice(null);
    } catch (err) {
      setNotice({ tone: 'danger', text: err.message || 'Failed to load student dashboard.' });
    }
  };

  useEffect(() => { loadDashboard(); }, []);

  const goTo = (section) => {
    setActiveSection(section);
    setSidebarOpen(false);
    document.getElementById(section)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  const removeSelectedFile = () => {
    setAnswerFile(null);
    const input = document.getElementById('student-answer-file');
    if (input) input.value = '';
  };

  const submitAnswer = async (event) => {
    event.preventDefault();
    setNotice(null);
    if (!selectedAssessment) {
      setNotice({ tone: 'danger', text: 'Choose an assignment first.' });
      return;
    }
    if (submissions.some((submission) => submission.assessment_id === selectedAssessment)) {
      setNotice({ tone: 'danger', text: 'You have already submitted an answer for this assignment.' });
      return;
    }
    if (!answerFile && !answer.trim()) {
      setNotice({ tone: 'danger', text: 'Enter your answer or upload a PDF, DOCX, or TXT file.' });
      return;
    }
    setSubmitting(true);
    try {
      if (answerFile) await api.submitAnswerFile(selectedAssessment, answerFile);
      else await api.submitAnswerText(selectedAssessment, answer.trim());
      setAnswer('');
      setAnswerFile(null);
      setNotice({ tone: 'success', text: 'Answer submitted successfully.' });
      await loadDashboard();
    } catch (err) {
      setNotice({ tone: 'danger', text: err.message || 'Submission failed.' });
    } finally {
      setSubmitting(false);
    }
  };

  const navItems = [
    { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
    { id: 'submissions', label: 'My Submissions', icon: ClipboardCheck },
    { id: 'results', label: 'My Results', icon: Trophy },
  ];

  return (
    <div className="app-shell student-shell">
      <div className={`sidebar-scrim${sidebarOpen ? ' open' : ''}`} onClick={() => setSidebarOpen(false)} aria-hidden="true" />
      <aside className={`sidebar${sidebarOpen ? ' open' : ''}`} aria-label="Student navigation">
        <div className="sidebar-brand">
          <BrandLogo compact />
          <div>
            <div className="brand-name">Satyank</div>
            <div className="brand-sub">Student workspace</div>
          </div>
        </div>

        <nav className="student-sidebar-nav" aria-label="Student sections">
          <div className="nav-group-label">Workspace</div>
          {navItems.map(({ id, label, icon: Icon }) => (
            <button
              type="button"
              key={id}
              className={`nav-item${activeSection === id ? ' active' : ''}`}
              onClick={() => goTo(id)}
            >
              <Icon size={18} aria-hidden="true" />
              <span>{label}</span>
            </button>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div className="profile-card">
            <div className="profile-avatar" aria-hidden="true">{(user.full_name || user.email || 'U').trim().charAt(0).toUpperCase()}</div>
            <div className="profile-meta">
              <strong>{user.full_name}</strong>
              <span className="profile-role">Student</span>
            </div>
            <button type="button" className="profile-logout" onClick={onLogout} title="Logout" aria-label="Logout">
              <LogOut size={16} aria-hidden="true" />
            </button>
          </div>
        </div>
      </aside>

      <div className="main-col">
        <header className="topbar">
          <button
            type="button"
            className="btn btn-ghost btn-sm btn-icon menu-toggle"
            onClick={() => setSidebarOpen((open) => !open)}
            aria-label="Open menu"
          >
            <Menu size={18} aria-hidden="true" />
          </button>
          <ol className="breadcrumb" aria-label="Breadcrumb">
            <li>Satyank</li>
            <li><ChevronRight size={14} aria-hidden="true" /><span>Student dashboard</span></li>
          </ol>
        </header>

        <main className="main-content student-main">
          <section id="dashboard" className="page-header student-page-header">
            <div className="page-header-main">
              <div>
                <p className="eyebrow">STUDENT DASHBOARD</p>
                <h1 className="page-title">Welcome, {user.full_name}</h1>
                <p className="page-subtitle">Review assignments, submit your answers, and track published results.</p>
              </div>
            </div>
            <div className="student-summary">
              <div><strong>{assessments.length}</strong><span>Assignments</span></div>
              <div><strong>{submissions.length}</strong><span>Submitted</span></div>
              <div><strong>{records.length}</strong><span>Published</span></div>
            </div>
          </section>

          {notice && (
            <div className={`alert alert-${notice.tone}`} role={notice.tone === 'danger' ? 'alert' : 'status'}>
              {notice.tone === 'success' ? <CheckCircle2 size={18} /> : <FileText size={18} />}
              <div className="alert-body">{notice.text}</div>
            </div>
          )}

          <div className="student-dashboard-grid">
            <section className="card student-submit-card">
              <div className="card-header">
                <div><h2 className="card-title">Submit an answer</h2><p className="card-description">Choose an assignment and submit text or an answer document.</p></div>
                <span className="badge badge-primary"><Upload size={13} /> Submission</span>
              </div>

              <form onSubmit={submitAnswer}>
                <div className="form-group">
                  <label className="form-label" htmlFor="student-assignment">Assignment</label>
                  <select id="student-assignment" className="form-input" value={selectedAssessment} onChange={(event) => setSelectedAssessment(event.target.value)}>
                    <option value="">Select an assignment</option>
                    {assessments.map((assessment) => <option key={assessment.id} value={assessment.id}>{assessment.title}</option>)}
                  </select>
                </div>

                <div className="form-group">
                  <label className="form-label" htmlFor="student-answer">Answer text</label>
                  <textarea
                    id="student-answer"
                    className="student-answer-input"
                    value={answer}
                    onChange={(event) => {
                      setAnswer(event.target.value);
                      if (event.target.value) removeSelectedFile();
                    }}
                    placeholder="Type or paste your answer here…"
                    disabled={submissions.some((submission) => submission.assessment_id === selectedAssessment)}
                  />
                </div>

                <div className="form-group">
                  <label className="form-label" htmlFor="student-answer-file">Answer document</label>
                  <input
                    id="student-answer-file"
                    className="student-file-input"
                    type="file"
                    accept=".pdf,.docx,.txt,application/pdf"
                    onChange={(event) => {
                      const file = event.target.files?.[0] || null;
                      setAnswerFile(file);
                      if (file) setAnswer('');
                    }}
                    disabled={submissions.some((submission) => submission.assessment_id === selectedAssessment)}
                  />
                  {answerFile && (
                    <div className="student-file-chip">
                      <FileText size={15} />
                      <span>{answerFile.name}</span>
                      <button type="button" className="student-file-remove" onClick={removeSelectedFile} aria-label={`Remove ${answerFile.name}`}>
                        <Trash2 size={14} />
                      </button>
                    </div>
                  )}
                  <p className="student-file-hint">Optional when answer text is provided. PDF, DOCX, or TXT.</p>
                </div>

                <button
                  type="submit"
                  className="btn btn-primary student-submit-button"
                  disabled={submitting || !selectedAssessment || submissions.some((submission) => submission.assessment_id === selectedAssessment)}
                >
                  <Upload size={16} /> {submitting ? 'Submitting…' : 'Submit Answer'}
                </button>
              </form>
            </section>

            <aside className="card student-assignment-card">
              <div className="card-header"><div><h2 className="card-title">Available assignments</h2><p className="card-description">Assignments ready for submission.</p></div></div>
              {assessments.length === 0 ? (
                <div className="empty-state"><div className="empty-state-icon"><ClipboardCheck size={22} /></div><h3 className="empty-state-title">No assignments available</h3><p className="empty-state-text">New assignments will appear here.</p></div>
              ) : assessments.map((assessment) => (
                <button type="button" className={`student-assignment-row${selectedAssessment === assessment.id ? ' active' : ''}`} key={assessment.id} onClick={() => setSelectedAssessment(assessment.id)}>
                  <span><strong>{assessment.title}</strong><small>{assessment.questions?.length || 1} question · {assessment.total_marks} marks</small></span>
                  <ChevronRight size={16} />
                </button>
              ))}
            </aside>
          </div>

          <section id="submissions" className="card student-history-card">
            <div className="card-header"><div><h2 className="card-title">My submissions</h2><p className="card-description">Track files submitted for grading and publication.</p></div></div>
            {submissions.length === 0 ? (
              <div className="empty-state"><div className="empty-state-icon"><FileText size={22} /></div><h3 className="empty-state-title">No submissions yet</h3><p className="empty-state-text">Your submitted answers will be listed here.</p></div>
            ) : submissions.map((submission) => (
              <div className="student-history-row" key={submission.id}>
                <div className="student-history-icon"><FileText size={18} /></div>
                <div className="student-history-copy"><strong>{submission.assessment_title}</strong><span>Submitted {submission.submitted_at ? new Date(submission.submitted_at).toLocaleString() : ''}</span></div>
                {submission.submission_status === 'published'
                  ? <span className="badge badge-success"><CheckCircle2 size={13} /> Published · {submission.percentage}%</span>
                  : submission.submission_status === 'under_review'
                    ? <span className="badge badge-warning"><Clock3 size={13} /> Being reviewed by your teacher</span>
                    : <span className="badge badge-neutral"><Clock3 size={13} /> Submitted · awaiting grading</span>}
              </div>
            ))}
          </section>

          <section id="results" className="card student-history-card">
            <div className="card-header"><div><h2 className="card-title">Published results</h2><p className="card-description">Marks and feedback released by your teacher.</p></div></div>
            {records.length === 0 ? (
              <div className="empty-state"><div className="empty-state-icon"><Trophy size={22} /></div><h3 className="empty-state-title">No published results</h3><p className="empty-state-text">Released results will appear here.</p></div>
            ) : records.map((record) => (
              <div className="student-history-row" key={record.id}>
                <div className="student-history-icon"><Trophy size={18} /></div>
                <div className="student-history-copy"><strong>{record.assessment_title}</strong><span>{record.published_at ? `Published ${new Date(record.published_at).toLocaleString()}` : 'Published result'}</span></div>
                <span className="student-result-score">{record.total_score}/{record.max_score} · {record.percentage}%</span>
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => viewResult(record.id)} disabled={openingId === record.id}>
                  {openResult?.id === record.id ? 'Hide feedback' : openingId === record.id ? 'Opening…' : 'View feedback'}
                </button>
              </div>
            ))}
            {openResult && (
              <div className="detail-body" style={{ marginTop: 16 }} aria-live="polite">
                <GradeDetail result={openResult} studentView />
              </div>
            )}
          </section>
        </main>
      </div>
    </div>
  );
}
