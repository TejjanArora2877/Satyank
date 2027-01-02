import React, { useState } from 'react';
import { KeyRound, LogOut, Server } from 'lucide-react';
import { api } from '../api';
import { ROLE_LABELS, useAuth, useDesktopChoice } from '../auth/AuthContext';
import { Field } from '../auth/SignInPages';
import { Alert, CardHeader, PageHeader, formatDateTime } from '../components/ui';

// One's own account: who you are signed in as, your password, signing out.
// In the desktop app: which Satyank this window shows, and changing it
const PLACES = {
  classroom: { title: 'Your classroom', text: 'You joined a classroom on your teacher’s computer. Your work is saved there, not on this computer.', action: 'Leave this classroom' },
  school: { title: 'Your school', text: 'This app shows your school’s Satyank. Nothing is stored on this computer.', action: 'Use another Satyank' },
  here: { title: 'Where Satyank runs', text: 'Satyank runs on this computer: your materials, grading and classes are stored here.', action: 'Use a school’s Satyank or join a classroom' },
};

function WhereItRuns() {
  const { mode, listener } = useAuth();
  const [note, setNote] = useState(null);
  const choose = useDesktopChoice();
  if (!choose) return null;
  const place = PLACES[listener === 'classroom' ? 'classroom' : mode === 'enterprise' ? 'school' : 'here'];
  const change = async () => {
    // Leaving someone else's computer: end the session there too
    if (place !== PLACES.here) await api.signOut().catch(() => {});
    const r = await choose();
    if (r?.restart) setNote('Close Satyank and open it again to choose. Your work stays on this computer.');
  };
  return (
    <section className="card">
      <h2 className="card-title"><Server size={17} aria-hidden="true" /> {place.title}</h2>
      <p className="muted">{place.text}</p>
      {note ? <Alert tone="info">{note}</Alert> : (
        <button type="button" className="btn btn-secondary" onClick={change}>{place.action}</button>
      )}
    </section>
  );
}

export default function AccountPage() {
  const { user, signedIn, signOut, mode } = useAuth();
  const [current, setCurrent] = useState('');
  const [password, setPassword] = useState('');
  const [again, setAgain] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [done, setDone] = useState(null);
  const mismatch = again.length > 0 && again !== password;
  const firstPassword = !user.has_password;

  const submit = async (e) => {
    e.preventDefault();
    if (password !== again) return;
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const res = await api.changePassword(firstPassword ? null : current, password);
      signedIn(res.user);
      setCurrent('');
      setPassword('');
      setAgain('');
      setDone(firstPassword
        ? 'Password set. You can now sign in from a browser with your username and this password.'
        : 'Password changed. Your other devices have been signed out.');
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <PageHeader
        title="Your account"
        subtitle={`Signed in as ${user.display_name} (${user.username}).`}
        actions={
          <button type="button" className="btn btn-secondary" onClick={signOut}>
            <LogOut size={16} aria-hidden="true" />
            Sign out
          </button>
        }
      />

      <section className="card">
        <CardHeader title="Details" />
        <dl className="detail-list">
          <div><dt>Name</dt><dd>{user.display_name}</dd></div>
          <div><dt>Username</dt><dd>{user.username}</dd></div>
          <div><dt>Role</dt><dd>{ROLE_LABELS[user.role]}{user.is_owner && mode === 'individual' ? ', owner of this installation' : ''}</dd></div>
          {user.email && <div><dt>Email</dt><dd>{user.email}</dd></div>}
          <div><dt>Last sign-in</dt><dd>{user.last_login_at ? formatDateTime(user.last_login_at) : '–'}</dd></div>
        </dl>
      </section>

      <section className="card">
        <CardHeader
          title={firstPassword ? 'Set a password' : 'Change password'}
          description={firstPassword
            ? (mode === 'individual'
              ? 'The Satyank app signs you in by itself. Set a password to also sign in from a browser on this computer.'
              : 'Set a password to sign in with your username.')
            : 'Changing your password signs you out on every other device.'}
        />
        {error && <Alert tone="danger">{error}</Alert>}
        {done && <Alert tone="success">{done}</Alert>}
        <form onSubmit={submit} className="narrow-form">
          {!firstPassword && (
            <Field id="acct-current" label="Current password" type="password" autoComplete="current-password"
              value={current} onChange={(e) => setCurrent(e.target.value)} disabled={busy} required maxLength={256} />
          )}
          <Field id="acct-new" label="New password" type="password" autoComplete="new-password"
            hint="At least 8 characters." value={password} onChange={(e) => setPassword(e.target.value)}
            disabled={busy} required minLength={8} maxLength={256} />
          <Field id="acct-again" label="New password again" type="password" autoComplete="new-password"
            value={again} onChange={(e) => setAgain(e.target.value)} disabled={busy} required maxLength={256}
            aria-invalid={mismatch || undefined} />
          {mismatch && <p className="form-error">The two passwords differ.</p>}
          <button type="submit" className="btn btn-primary"
            disabled={busy || password.length < 8 || password !== again || (!firstPassword && !current)}>
            {busy ? <span className="spinner" aria-hidden="true" /> : <KeyRound size={16} aria-hidden="true" />}
            {busy ? 'Saving…' : firstPassword ? 'Set password' : 'Change password'}
          </button>
        </form>
      </section>
      <WhereItRuns />
    </div>
  );
}
