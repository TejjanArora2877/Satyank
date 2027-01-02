import React, { Suspense, lazy, useState, useEffect, useCallback, useRef } from 'react';
import { HashRouter, Navigate, useLocation, useNavigate } from 'react-router-dom';
import Sidebar, { TopBar } from './components/Sidebar';
import ReferenceMaterials from './components/ReferenceMaterials';
import AssessmentsRubrics from './components/AssessmentsRubrics';
import GradeSubmissions from './components/GradeSubmissions';
import ResultsReview from './components/ResultsReview';
import SchoolConnections from './components/SchoolConnections';
import { api, isAbortError } from './api';
import { AuthProvider, useAuth } from './auth/AuthContext';
import { SignedOutRoutes, StartupScreen, useLeaveAuthPages } from './auth/SignInPages';
import AccountPage from './account/AccountPage';
import PeoplePage from './admin/PeoplePage';
import StudentShell from './student/StudentShell';
import { LoadingRow } from './components/ui';

// The code pages bring the editor, Markdown and maths: loaded when first opened
const ProblemsPage = lazy(() => import('./coding/ProblemsPage'));
const PlaygroundPage = lazy(() => import('./coding/PlaygroundPage'));
const CodeGradingPage = lazy(() => import('./coding/CodeGradingPage'));
const ClassesPage = lazy(() => import('./teaching/ClassesPage'));
const AssignmentsPage = lazy(() => import('./teaching/AssignmentsPage'));
const ClassroomPage = lazy(() => import('./admin/ClassroomPage'));

const HEALTH_POLL_MS = 30000;
const HEALTH_TIMEOUT_MS = 10000;
const OFFLINE_STATUS = { status: 'offline', ollama_ready: false };

// Below this window width the sidebar starts as an icon rail
const NARROW_WINDOW = '(max-width: 1199px)';

// The sidebar follows the window width until the user toggles it; crossing the
// breakpoint again hands control back to the width.
function useSidebarCollapsed() {
  const [collapsed, setCollapsed] = useState(() => window.matchMedia(NARROW_WINDOW).matches);
  useEffect(() => {
    const query = window.matchMedia(NARROW_WINDOW);
    const onChange = (e) => setCollapsed(e.matches);
    query.addEventListener('change', onChange);
    return () => query.removeEventListener('change', onChange);
  }, []);
  const toggle = useCallback(() => setCollapsed((c) => !c), []);
  return [collapsed, toggle];
}

// Each section has its own address (#/materials, #/people, ...). Hash addresses, because
// the API also answers at unprefixed paths such as /assessments.
const STAFF_SECTIONS = ['materials', 'assessments', 'problems', 'playground', 'grade', 'results', 'code', 'classes', 'assignments', 'school', 'account'];
// People are managed by a School's admins; a classroom is hosted by the teacher whose computer it is
const extraSections = (user, mode) => (mode === 'individual'
  ? (user.manages_all ? ['classroom'] : []) : (user.role === 'admin' ? ['people'] : []));

export default function App() {
  return (
    <HashRouter>
      <AuthProvider>
        <Root />
      </AuthProvider>
    </HashRouter>
  );
}

function Root() {
  const auth = useAuth();
  if (auth.loading) return <StartupScreen />;
  if (!auth.user) {
    return auth.error ? <StartupScreen error={auth.error} onRetry={auth.refresh} /> : <SignedOutRoutes />;
  }
  return <SignedIn student={auth.user.role === 'student'} />;
}

function SignedIn({ student }) {
  useLeaveAuthPages();
  return student ? <StudentShell /> : <StaffShell />;
}

function StaffShell() {
  const { user, mode } = useAuth();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const sections = [...STAFF_SECTIONS, ...extraSections(user, mode)];
  const requested = pathname.replace(/^\/+/, '').split('/')[0];
  const activeSection = sections.includes(requested) ? requested : null;
  const setActiveSection = useCallback((id) => navigate(`/${id}`), [navigate]);
  const [sidebarCollapsed, toggleSidebar] = useSidebarCollapsed();
  const scrollRef = useRef(null);

  // A new section starts at its top, not wherever the last one was scrolled to
  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  }, [activeSection]);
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

  if (!activeSection) return <Navigate to="/materials" replace />;

  return (
    <div className={`app-shell${sidebarCollapsed ? ' rail' : ''}`}>
      <Sidebar
        activeSection={activeSection}
        onSelectSection={setActiveSection}
        healthStatus={healthStatus}
        collapsed={sidebarCollapsed}
        user={user}
      />

      <div className="main-col">
      <TopBar
        activeSection={activeSection}
        sidebarCollapsed={sidebarCollapsed}
        onToggleSidebar={toggleSidebar}
      />

      <div className="main-scroll" ref={scrollRef}>
      <main className="main-content">
        <div key={activeSection} className="section-enter">
        {activeSection === 'materials' && <ReferenceMaterials />}
        {activeSection === 'assessments' && (
          <AssessmentsRubrics
            {...assessmentProps}
            selectedAssessmentId={selectedAssessmentId}
            onSelectAssessment={setSelectedAssessmentId}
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
        {['problems', 'playground', 'code', 'classes', 'assignments', 'classroom'].includes(activeSection) && (
          <Suspense fallback={<LoadingRow>Loading…</LoadingRow>}>
            {activeSection === 'problems' && <ProblemsPage />}
            {activeSection === 'playground' && <PlaygroundPage />}
            {activeSection === 'code' && <CodeGradingPage />}
            {activeSection === 'classes' && <ClassesPage />}
            {activeSection === 'assignments' && <AssignmentsPage />}
            {activeSection === 'classroom' && <ClassroomPage />}
          </Suspense>
        )}
        {activeSection === 'school' && <SchoolConnections />}
        {activeSection === 'people' && <PeoplePage />}
        {activeSection === 'account' && <AccountPage />}
        </div>
      </main>
      </div>
      </div>
    </div>
  );
}
