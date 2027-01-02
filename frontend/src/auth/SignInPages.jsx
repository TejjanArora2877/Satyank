import React, { forwardRef, useEffect, useRef, useState } from 'react';
import { Link, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { api } from '../api';
import { BrandMark } from '../components/Sidebar';
import WindowControls, { useDesktopWindow } from '../components/WindowControls';
import { Alert } from '../components/ui';
import { useAuth, useDesktopChoice } from './AuthContext';

// Pages for someone who isn't signed in: sign in, set a password with a code, and (on the
// computer running Satyank, before any account exists) create the first admin.

function AuthLayout({ title, subtitle, children, footer }) {
  const desktopWindow = useDesktopWindow();
  return (
    <div className="auth-page">
      <div className="auth-titlebar">
        {desktopWindow && <WindowControls maximized={desktopWindow.maximized} />}
      </div>
      <main className="auth-main">
        <div className="auth-card">
          <div className="auth-brand">
            <BrandMark />
            <span className="brand-name">Satyank</span>
          </div>
          <h1 className="auth-title">{title}</h1>
          {subtitle && <p className="auth-subtitle">{subtitle}</p>}
          {children}
        </div>
        {footer && <div className="auth-footer">{footer}</div>}
      </main>
    </div>
  );
}

export const Field = forwardRef(function Field({ id, label, hint, ...props }, ref) {
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>{label}</label>
      <input id={id} ref={ref} className="form-input" {...props} />
      {hint && <p className="form-hint">{hint}</p>}
    </div>
  );
});

function useAutofocus() {
  const ref = useRef(null);
  useEffect(() => ref.current?.focus(), []);
  return ref;
}

// The organization's own sign-in (Enterprise): the server sends the browser to the
// provider and back, and comes back here with ?error=... if it didn't work
// The desktop app opens organization sign-in in the system browser: Google and Microsoft
// refuse it inside an app's web view (backend/desktop_client.py)
const desktopSignIn = () => window.pywebview?.api?.sign_in_with_browser;

function ProviderButtons({ providers, disabled }) {
  const [inBrowser, setInBrowser] = useState(null);
  if (!providers?.length) return null;
  const go = async (p) => {
    if (desktopSignIn()) {
      if (await window.pywebview.api.sign_in_with_browser(p.id)) {
        setInBrowser(p.name);
        return;
      }
    }
    const next = window.location.hash && !window.location.hash.startsWith('#/sign-in') ? `/${window.location.hash}` : '/';
    window.location.assign(`${p.start_url}?next=${encodeURIComponent(next)}`);
  };
  return (
    <>
      <div className="auth-providers">
        {providers.map((p) => (
          <button key={p.id} type="button" className="btn btn-secondary auth-provider" onClick={() => go(p)} disabled={disabled}>
            Sign in with {p.name}
          </button>
        ))}
      </div>
      {inBrowser && <Alert tone="info">Finish signing in with {inBrowser} in your browser. Satyank opens by itself when you’re done.</Alert>}
      <div className="auth-divider"><span>or with a Satyank password</span></div>
    </>
  );
}

// In the desktop app's window on a classroom or a school: back to the first-start choice
function UseAnother({ classroom }) {
  const change = useDesktopChoice();
  if (!change) return null;
  return (
    <button type="button" className="btn btn-ghost btn-sm" onClick={change}>
      {classroom ? 'Join a different classroom' : 'Use another Satyank'}
    </button>
  );
}

function SignIn() {
  const { signedIn, mode, providers, listener } = useAuth();
  const classroom = listener === 'classroom';
  const location = useLocation();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(() => new URLSearchParams(location.search).get('error'));
  const first = useAutofocus();

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const { user } = await api.signIn(username.trim(), password);
      signedIn(user);
    } catch (err) {
      setError(err.message);
      setPassword('');
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthLayout
      title={classroom ? 'Sign in to your class' : 'Sign in'}
      subtitle={classroom ? 'Use the username and password from your class’s sign-in sheet. First time? Use the code from the sheet below.'
        : providers?.length
          ? "Use your school or college account, or a Satyank username and password."
          : 'Use the username and password from your school or college.'}
      footer={mode === 'individual' && !classroom
        ? 'On the computer that runs Satyank, open the Satyank app instead: it signs you in by itself.'
        : <UseAnother classroom={classroom} />}
    >
      {error && <Alert tone="danger">{error}</Alert>}
      <ProviderButtons providers={providers} disabled={busy} />
      <form onSubmit={submit}>
        <Field id="signin-username" label="Username" ref={first} autoComplete="username" value={username}
          onChange={(e) => setUsername(e.target.value)} disabled={busy} required maxLength={64} />
        <Field id="signin-password" label="Password" type="password" autoComplete="current-password"
          value={password} onChange={(e) => setPassword(e.target.value)} disabled={busy} required maxLength={256} />
        <button type="submit" className="btn btn-primary auth-submit" disabled={busy || !username.trim() || !password}>
          {busy && <span className="spinner" aria-hidden="true" />}
          {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
      <p className="auth-alt">
        New here, or forgot your password? <Link to="/set-password">Use a code from your teacher</Link>
      </p>
    </AuthLayout>
  );
}

function SetPassword() {
  const { signedIn } = useAuth();
  const [username, setUsername] = useState('');
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [again, setAgain] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const first = useAutofocus();
  const mismatch = again.length > 0 && again !== password;

  const submit = async (e) => {
    e.preventDefault();
    if (password !== again) return;
    setBusy(true);
    setError(null);
    try {
      const { user } = await api.redeemCode(username.trim(), code, password);
      signedIn(user);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthLayout
      title="Set your password"
      subtitle="Enter your username and the code your teacher or admin gave you. A code works once."
    >
      {error && <Alert tone="danger">{error}</Alert>}
      <form onSubmit={submit}>
        <Field id="code-username" label="Username" ref={first} autoComplete="username" value={username}
          onChange={(e) => setUsername(e.target.value)} disabled={busy} required maxLength={64} />
        <Field id="code-code" label="Code" placeholder="ABCD-EFGH-JKMN" autoComplete="one-time-code"
          value={code} onChange={(e) => setCode(e.target.value.toUpperCase())} disabled={busy} required
          maxLength={32} spellCheck={false} />
        <Field id="code-password" label="New password" type="password" autoComplete="new-password"
          hint="At least 8 characters." value={password} onChange={(e) => setPassword(e.target.value)}
          disabled={busy} required minLength={8} maxLength={256} />
        <Field id="code-again" label="New password again" type="password" autoComplete="new-password"
          value={again} onChange={(e) => setAgain(e.target.value)} disabled={busy} required maxLength={256}
          aria-invalid={mismatch || undefined} />
        {mismatch && <p className="form-error">The two passwords differ.</p>}
        <button type="submit" className="btn btn-primary auth-submit"
          disabled={busy || !username.trim() || !code.trim() || password.length < 8 || password !== again}>
          {busy && <span className="spinner" aria-hidden="true" />}
          {busy ? 'Setting password…' : 'Set password and sign in'}
        </button>
      </form>
      <p className="auth-alt"><Link to="/sign-in">Back to sign in</Link></p>
    </AuthLayout>
  );
}

function FirstAdmin() {
  const { signedIn } = useAuth();
  const [name, setName] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [again, setAgain] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const first = useAutofocus();
  const mismatch = again.length > 0 && again !== password;

  const submit = async (e) => {
    e.preventDefault();
    if (password !== again) return;
    setBusy(true);
    setError(null);
    try {
      const { user } = await api.setUpFirstAdmin(username.trim(), name.trim(), password);
      signedIn(user);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthLayout
      title="Create the first admin"
      subtitle="Satyank has no accounts yet. The admin adds teachers and students next. This page works only on the computer running Satyank."
    >
      {error && <Alert tone="danger">{error}</Alert>}
      <form onSubmit={submit}>
        <Field id="setup-name" label="Your name" ref={first} autoComplete="name" value={name}
          onChange={(e) => setName(e.target.value)} disabled={busy} maxLength={120} />
        <Field id="setup-username" label="Username" autoComplete="username" value={username}
          hint="Letters, digits and . _ @ -" onChange={(e) => setUsername(e.target.value)} disabled={busy}
          required maxLength={64} />
        <Field id="setup-password" label="Password" type="password" autoComplete="new-password"
          hint="At least 8 characters." value={password} onChange={(e) => setPassword(e.target.value)}
          disabled={busy} required minLength={8} maxLength={256} />
        <Field id="setup-again" label="Password again" type="password" autoComplete="new-password"
          value={again} onChange={(e) => setAgain(e.target.value)} disabled={busy} required maxLength={256}
          aria-invalid={mismatch || undefined} />
        {mismatch && <p className="form-error">The two passwords differ.</p>}
        <button type="submit" className="btn btn-primary auth-submit"
          disabled={busy || !username.trim() || password.length < 8 || password !== again}>
          {busy && <span className="spinner" aria-hidden="true" />}
          {busy ? 'Creating…' : 'Create admin and sign in'}
        </button>
      </form>
    </AuthLayout>
  );
}

export function SignedOutRoutes() {
  const { needsSetup } = useAuth();
  return (
    <Routes>
      <Route path="/setup" element={needsSetup ? <FirstAdmin /> : <Navigate to="/sign-in" replace />} />
      <Route path="/set-password" element={<SetPassword />} />
      <Route path="*" element={needsSetup ? <Navigate to="/setup" replace /> : <SignIn />} />
    </Routes>
  );
}

// Shown while the first answer from the backend is awaited, or when it never comes
export function StartupScreen({ error, onRetry }) {
  return (
    <AuthLayout title={error ? "Satyank isn't reachable" : 'Opening Satyank…'} subtitle={error || null}>
      {error && (
        <button type="button" className="btn btn-primary auth-submit" onClick={onRetry}>Try again</button>
      )}
    </AuthLayout>
  );
}

// After signing in, a sign-in page's address leads into the app
export function useLeaveAuthPages() {
  const navigate = useNavigate();
  useEffect(() => {
    const path = window.location.hash.replace(/^#/, '');
    if (['/sign-in', '/set-password', '/setup'].includes(path)) navigate('/', { replace: true });
  }, [navigate]);
}
