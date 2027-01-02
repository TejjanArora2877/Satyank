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

// In the desktop app's window on a classroom or a school: the ones used before, or a new one
function UseAnother({ classroom }) {
  const change = useDesktopChoice();
  if (!change) return null;
  return (
    <button type="button" className="btn btn-ghost btn-sm" onClick={change}>
      {classroom ? 'Switch classroom' : 'Use another Satyank'}
    </button>
  );
}

function SignIn() {
  const { signedIn, mode, providers, listener, canAskToJoin } = useAuth();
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
      subtitle={classroom ? 'Use the username and password from your class’s sign-in sheet. First time? Use a code from your teacher, or ask to join.'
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
        {canAskToJoin ? 'Have a code from your teacher, or forgot your password?' : 'New here, or forgot your password?'}{' '}
        <Link to="/set-password">Use a code from your teacher</Link>
      </p>
      {canAskToJoin && <p className="auth-alt">New here? <Link to="/join">Ask to join a class</Link></p>}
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

// A student without an account asks to join a class; a teacher approves it
function AskToJoin() {
  const { listener } = useAuth();
  const [code, setCode] = useState('');
  const [classes, setClasses] = useState(null);
  const [needsCode, setNeedsCode] = useState(listener !== 'classroom');
  const [form, setForm] = useState({ class_id: '', name: '', roll_no: '', username: '', password: '', again: '' });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [sent, setSent] = useState(null);
  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.value }));
  const mismatch = form.again.length > 0 && form.again !== form.password;

  const load = async (given) => {
    setBusy(true);
    setError(null);
    try {
      const res = await api.classesToJoin(given);
      setClasses(res.classes);
      if (res.classes.length === 1) setForm((f) => ({ ...f, class_id: res.classes[0].id }));
    } catch (err) {
      setError(err.message);
      setNeedsCode(true);
    } finally {
      setBusy(false);
    }
  };
  // In a classroom the student already typed the code to get here, and the app passes it on
  useEffect(() => { if (listener === 'classroom') load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const submit = async (e) => {
    e.preventDefault();
    if (mismatch) return;
    setBusy(true);
    setError(null);
    try {
      await api.askToJoin({ class_id: form.class_id, name: form.name.trim(), roll_no: form.roll_no.trim(),
        username: form.username.trim(), password: form.password, code: code || null });
      setSent(classes.find((c) => c.id === form.class_id)?.name);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  const back = <p className="auth-alt"><Link to="/sign-in">Back to sign in</Link></p>;

  if (sent) {
    return (
      <AuthLayout title="Request sent" subtitle={`Your teacher needs to approve it. Then sign in to ${sent} as ${form.username.trim()} with the password you chose.`}>
        <Link to="/sign-in" className="btn btn-primary auth-submit">Go to sign in</Link>
      </AuthLayout>
    );
  }
  if (!classes) {
    return (
      <AuthLayout title="Ask to join a class" subtitle={needsCode ? 'Type the join code from your teacher.' : 'Loading the classes…'}>
        {error && <Alert tone="danger">{error}</Alert>}
        {needsCode && (
          <form onSubmit={(e) => { e.preventDefault(); load(code); }}>
            <Field id="join-code" label="Join code" placeholder="ABCD-EFGH" value={code} autoComplete="off" spellCheck={false}
              onChange={(e) => setCode(e.target.value.toUpperCase())} disabled={busy} required maxLength={32} autoFocus />
            <button type="submit" className="btn btn-primary auth-submit" disabled={busy || !code.trim()}>{busy ? 'Checking…' : 'Continue'}</button>
          </form>
        )}
        {back}
      </AuthLayout>
    );
  }
  if (!classes.length) {
    return (
      <AuthLayout title="No classes to join" subtitle="None of the classes here take requests right now. Ask your teacher to add you.">
        {back}
      </AuthLayout>
    );
  }
  return (
    <AuthLayout title="Ask to join a class" subtitle="Your teacher approves the request before you can sign in.">
      {error && <Alert tone="danger">{error}</Alert>}
      <form onSubmit={submit}>
        <div className="form-group">
          <label className="form-label" htmlFor="join-class">Class</label>
          <select id="join-class" className="form-select" value={form.class_id} onChange={set('class_id')} disabled={busy} required>
            <option value="">Choose your class…</option>
            {classes.map((c) => (
              <option key={c.id} value={c.id}>{c.name}{c.section ? `, ${c.section}` : ''}{c.teachers ? ` (${c.teachers})` : ''}</option>
            ))}
          </select>
        </div>
        <Field id="join-name" label="Your full name" autoComplete="name" value={form.name} onChange={set('name')} disabled={busy} required maxLength={120} />
        <Field id="join-roll" label="Roll number (optional)" autoComplete="off" value={form.roll_no} onChange={set('roll_no')} disabled={busy} maxLength={40} />
        <Field id="join-username" label="Choose a username" autoComplete="username" hint="Letters, digits and . _ @ -" value={form.username}
          onChange={set('username')} disabled={busy} required minLength={2} maxLength={64} spellCheck={false} />
        <Field id="join-password" label="Choose a password" type="password" autoComplete="new-password" hint="At least 8 characters."
          value={form.password} onChange={set('password')} disabled={busy} required minLength={8} maxLength={256} />
        <Field id="join-again" label="Password again" type="password" autoComplete="new-password" value={form.again}
          onChange={set('again')} disabled={busy} required maxLength={256} aria-invalid={mismatch || undefined} />
        {mismatch && <p className="form-error">The two passwords differ.</p>}
        <button type="submit" className="btn btn-primary auth-submit"
          disabled={busy || !form.class_id || !form.name.trim() || !form.username.trim() || form.password.length < 8 || form.password !== form.again}>
          {busy ? 'Sending…' : 'Send request'}
        </button>
      </form>
      {back}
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
  const { needsSetup, canAskToJoin } = useAuth();
  return (
    <Routes>
      <Route path="/setup" element={needsSetup ? <FirstAdmin /> : <Navigate to="/sign-in" replace />} />
      <Route path="/set-password" element={<SetPassword />} />
      <Route path="/join" element={canAskToJoin ? <AskToJoin /> : <Navigate to="/sign-in" replace />} />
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
    if (['/sign-in', '/set-password', '/setup', '/join'].includes(path)) navigate('/', { replace: true });
  }, [navigate]);
}
