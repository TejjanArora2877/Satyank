import React, { useState, useEffect, useCallback, useRef } from 'react';
import Sidebar, { TopBar } from './components/Sidebar';
import ReferenceMaterials from './components/ReferenceMaterials';
import AssessmentsRubrics from './components/AssessmentsRubrics';
import GradeSubmissions from './components/GradeSubmissions';
import ResultsReview from './components/ResultsReview';
import SubmissionsReview from './components/SubmissionsReview';
import { api, isAbortError } from './api';
import AuthPage from './components/AuthPage';
import StudentDashboard from './components/StudentDashboard';

const HEALTH_POLL_MS = 30000;
const HEALTH_TIMEOUT_MS = 10000;
const OFFLINE_STATUS = { status: 'offline', ollama_ready: false };

export function WorkspaceApp({ user, onLogout }) {
  const [activeSection, setActiveSection] = useState('materials');
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const closeSidebar = useCallback(() => setSidebarOpen(false), []);
  const [healthStatus, setHealthStatus] = useState(null);
  const [selectedAssessmentId, setSelectedAssessmentId] = useState('');
  const [gradingResult, setGradingResult] = useState(null);

  // Assessments are loaded once here and shared by every section; a section that
  // changes them calls refreshAssessments().
  const [assessments, setAssessments] = useState([]);
  const [assessmentsLoading, setAssessmentsLoading] = useState(false);
  const [assessmentsError, setAssessmentsError] = useState(null);
  const assessmentsRequest = useRef(null);

  const refreshAssessments = useCallback(async () => {
    assessmentsRequest.current?.abort();
    const controller = new AbortController();
    assessmentsRequest.current = controller;
    try {
      setAssessmentsLoading(true);
      const res = await api.getAssessments(controller.signal);
      setAssessments(res.assessments || []);
      setAssessmentsError(null);
    } catch (err) {
      if (isAbortError(err)) return;
      setAssessmentsError(err.message || 'Failed to load assessments.');
    } finally {
      if (assessmentsRequest.current === controller) {
        assessmentsRequest.current = null;
        setAssessmentsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    refreshAssessments();
    return () => assessmentsRequest.current?.abort();
  }, [refreshAssessments]);

  // Poll system health every 30 s while the page is visible. The status is stored only
  // when it changes, so an unchanged poll doesn't re-render the app.
  useEffect(() => {
    let timer = null;
    let controller = null;
    let lastJson = null;

    const update = (data) => {
      const json = JSON.stringify(data);
      if (json !== lastJson) {
        lastJson = json;
        setHealthStatus(data);
      }
    };

    const fetchHealth = async () => {
      clearTimeout(timer);
      controller?.abort();
      controller = new AbortController();
      const current = controller;
      const timeout = setTimeout(() => current.abort(), HEALTH_TIMEOUT_MS);
      try {
        update(await api.getHealth(current.signal));
      } catch (err) {
        // A request cancelled because a newer one started is not a failure
        if (current !== controller) return;
        if (!isAbortError(err)) console.error('Health check failed:', err);
        update(OFFLINE_STATUS);
      } finally {
        clearTimeout(timeout);
      }
      if (current === controller && !document.hidden) {
        timer = setTimeout(fetchHealth, HEALTH_POLL_MS);
      }
    };

    const onVisibilityChange = () => {
      if (document.hidden) {
        clearTimeout(timer);
      } else {
        fetchHealth();
      }
    };

    fetchHealth();
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange);
      clearTimeout(timer);
      controller?.abort();
      controller = null;
    };
  }, []);

  const handleGradingSuccess = useCallback((result) => {
    setGradingResult(result);
    setActiveSection('results');
  }, []);

  const assessmentProps = {
    assessments,
    assessmentsLoading,
    assessmentsError,
    refreshAssessments,
  };

  return (
    <div className="app-shell">
      <Sidebar
        activeSection={activeSection}
        onSelectSection={setActiveSection}
        healthStatus={healthStatus}
        open={sidebarOpen}
        onClose={closeSidebar}
        user={user}
        onLogout={onLogout}
      />

      <div className="main-col">
      <TopBar
        activeSection={activeSection}
        sidebarOpen={sidebarOpen}
        onToggleSidebar={() => setSidebarOpen((o) => !o)}
      />

      <main className="main-content">
        {activeSection === 'materials' && <ReferenceMaterials />}
        {activeSection === 'assessments' && (
          <AssessmentsRubrics
            {...assessmentProps}
            selectedAssessmentId={selectedAssessmentId}
            onSelectAssessment={setSelectedAssessmentId}
          />
        )}
        {activeSection === 'submissions' && (
          <SubmissionsReview
            {...assessmentProps}
            selectedAssessmentId={selectedAssessmentId}
            onSelectAssessment={setSelectedAssessmentId}
            onGoTo={setActiveSection}
          />
        )}
        {activeSection === 'grade' && (
          <GradeSubmissions
            {...assessmentProps}
            selectedAssessmentId={selectedAssessmentId}
            onSelectAssessment={setSelectedAssessmentId}
            onGradingSuccess={handleGradingSuccess}
            onGoTo={setActiveSection}
          />
        )}
        {activeSection === 'results' && (
          <ResultsReview
            assessments={assessments}
            result={gradingResult}
            onNewEvaluation={() => {
              setGradingResult(null);
              setActiveSection('grade');
            }}
            onGoTo={setActiveSection}
          />
        )}
      </main>
      </div>
    </div>
  );
}

export default function App() {
  const [user, setUser] = useState(null);
  const [checking, setChecking] = useState(true);

  useEffect(() => {
    api.me()
      .then(setUser)
      .catch(() => setUser(null))
      .finally(() => setChecking(false));
  }, []);

  const logout = async () => {
    try { await api.logout(); } catch (_) {}
    setUser(null);
  };

  if (checking) return <div className="auth-page"><div className="auth-card">Loading…</div></div>;
  if (!user) return <AuthPage onAuthenticated={setUser} />;
  if (user.role === 'student') return <StudentDashboard user={user} onLogout={logout} />;
  return <WorkspaceApp user={user} onLogout={logout} />;
}
