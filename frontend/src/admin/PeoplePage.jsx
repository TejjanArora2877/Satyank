import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Copy, KeyRound, LogOut, Power, RefreshCw, UserPlus, Users } from 'lucide-react';
import { api, isAbortError } from '../api';
import { ROLE_LABELS, useAuth } from '../auth/AuthContext';
import {
  Alert, CardHeader, EmptyState, LoadingRow, PageHeader, SearchInput, SegmentedControl, formatDateTime,
} from '../components/ui';

const ROLE_FILTERS = [
  { value: '', label: 'Everyone' },
  { value: 'teacher', label: 'Teachers' },
  { value: 'student', label: 'Students' },
  { value: 'admin', label: 'Admins' },
];

const EVENT_LABELS = {
  signin: 'Signed in',
  signin_failed: 'Sign-in refused',
  signout: 'Signed out',
  user_created: 'Account created',
  user_updated: 'Account changed',
  password_set: 'Password set',
  code_issued: 'Code issued',
  code_redeemed: 'Code used',
  code_failed: 'Code refused',
  signed_out_by_admin: 'Signed out by an admin',
  join_requested: 'Asked to join a class',
  join_approved: 'Request to join approved',
  join_declined: 'Request to join declined',
  join_code_changed: 'Join code made',
  join_code_removed: 'Join code turned off',
  oidc_linked: 'Organization account linked',
  oidc_unknown: 'Organization sign-in refused (no account)',
  oidc_student_created: 'Student account made at sign-in',
};

// Enterprise: which organization sign-ins are set up, and what to register with them
function SignInSetup() {
  const { mode } = useAuth();
  const [setup, setSetup] = useState(null);
  useEffect(() => {
    if (mode !== 'enterprise') return undefined;
    const c = new AbortController();
    api.getSignInSetup(c.signal).then(setSetup).catch(() => {});
    return () => c.abort();
  }, [mode]);
  if (mode !== 'enterprise' || !setup) return null;
  return (
    <section className="card">
      <CardHeader title="Organization sign-in"
                  description="People sign in with their Google or Microsoft account. Set it up in the server's .env file." />
      {!setup.public_base_url && <Alert tone="warning">Set PUBLIC_BASE_URL to the address people use to reach this server.</Alert>}
      {setup.providers.length === 0 ? (
        <p className="cell-sub">Not set up. Add GOOGLE_SIGNIN_* or MICROSOFT_SIGNIN_* settings, then restart Satyank.</p>
      ) : (
        <ul className="detail-list">
          {setup.providers.map((p) => (
            <li key={p.id}><strong>{p.name}</strong>: register the redirect URI <code>{p.redirect_uri}</code></li>
          ))}
        </ul>
      )}
      <p className="cell-sub">
        {setup.auto_student_domain
          ? `Someone from ${setup.auto_student_domain} who has no account yet gets a student account when they first sign in.`
          : 'Only people already on a class roster, or added here, can sign in.'}
      </p>
    </section>
  );
}

function statusOf(u) {
  if (u.disabled) return { tone: 'danger', label: 'Turned off' };
  if (!u.has_password && !u.is_owner) return { tone: 'warning', label: 'Waiting for password' };
  return { tone: 'success', label: 'Active' };
}

// Shows a new code once, with what to tell its person
function CodeNotice({ notice, onClose }) {
  const [copied, setCopied] = useState(false);
  const ref = useRef(null);
  // Shown at the top of the page: bring it into view wherever the admin clicked
  useEffect(() => ref.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }), [notice]);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(notice.code);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };
  return (
    <div ref={ref}>
    <Alert
      tone="success"
      title={`Code for ${notice.user.display_name} (${notice.user.username})`}
      action={<button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>Done</button>}
    >
      <div className="code-notice">
        <code className="one-time-code">{notice.code}</code>
        <button type="button" className="btn btn-secondary btn-sm" onClick={copy}>
          <Copy size={14} aria-hidden="true" />
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <p className="cell-sub">
        Shown only now. They choose “Use a code from your teacher” on the sign-in page, then enter
        their username and this code. It works once, until {formatDateTime(notice.code_expires_at)}.
      </p>
    </Alert>
    </div>
  );
}

function AddPerson({ onCreated }) {
  const [role, setRole] = useState('student');
  const [username, setUsername] = useState('');
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await api.createUser({
        username: username.trim(), display_name: name.trim(), role, email: email.trim() || null,
      });
      setUsername('');
      setName('');
      setEmail('');
      onCreated(res);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card">
      <CardHeader
        title="Add a person"
        description="They get a one-time code to set their own password. Students in a class can also be added from a roster later."
      />
      {error && <Alert tone="danger">{error}</Alert>}
      <form onSubmit={submit}>
        <div className="form-row-4">
          <div className="form-group">
            <label className="form-label" htmlFor="person-role">Role</label>
            <select id="person-role" className="form-select" value={role} onChange={(e) => setRole(e.target.value)}
              disabled={busy}>
              <option value="student">Student</option>
              <option value="teacher">Teacher</option>
              <option value="admin">Admin</option>
            </select>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="person-username">Username</label>
            <input id="person-username" className="form-input" value={username} placeholder="e.g. roll number"
              onChange={(e) => setUsername(e.target.value)} disabled={busy} required maxLength={64} />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="person-name">Name</label>
            <input id="person-name" className="form-input" value={name}
              onChange={(e) => setName(e.target.value)} disabled={busy} maxLength={120} />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="person-email">Email (optional)</label>
            <input id="person-email" type="email" className="form-input" value={email}
              onChange={(e) => setEmail(e.target.value)} disabled={busy} maxLength={254} />
          </div>
        </div>
        <button type="submit" className="btn btn-primary" disabled={busy || !username.trim()}>
          {busy ? <span className="spinner" aria-hidden="true" /> : <UserPlus size={16} aria-hidden="true" />}
          {busy ? 'Adding…' : 'Add person'}
        </button>
      </form>
    </section>
  );
}

// Lets students without an account ask to join a class; its teacher approves them
function JoinCode() {
  const [code, setCode] = useState(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  useEffect(() => { api.getJoinCode().then((r) => setCode(r.code)).catch((err) => setError(err.message)); }, []);
  const act = async (fn) => {
    setBusy(true);
    setError(null);
    try {
      setCode((await fn()).code);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="card">
      <CardHeader title="Join code" description="Students without an account use it to ask to join a class. Nobody gets in until the class’s teacher approves." />
      {error && <Alert tone="danger">{error}</Alert>}
      {code ? (
        <div className="join-code">
          <span className="mono join-code-value">{code}</span>
          <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => act(api.newJoinCode)}>Replace with a new code</button>
          <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={() => act(api.removeJoinCode)}>Turn off</button>
        </div>
      ) : code === null && (
        <button type="button" className="btn btn-secondary" disabled={busy} onClick={() => act(api.newJoinCode)}>Turn on and make a code</button>
      )}
    </section>
  );
}

export default function PeoplePage() {
  const { user: me } = useAuth();
  const [role, setRole] = useState('');
  const [query, setQuery] = useState('');
  const [people, setPeople] = useState({ users: [], total: 0 });
  const [events, setEvents] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const request = useRef(null);

  const load = useCallback(async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    try {
      const [list, audit] = await Promise.all([
        api.getUsers({ role, q: query.trim() }, controller.signal),
        api.getAuditLog(50, controller.signal),
      ]);
      setPeople(list);
      setEvents(audit.events);
      setError(null);
    } catch (err) {
      if (!isAbortError(err)) setError(err.message);
    } finally {
      if (request.current === controller) setLoading(false);
    }
  }, [role, query]);

  useEffect(() => {
    const timer = setTimeout(load, query ? 250 : 0);
    return () => clearTimeout(timer);
  }, [load, query]);
  useEffect(() => () => request.current?.abort(), []);

  const act = async (u, action) => {
    setBusyId(u.id);
    setError(null);
    try {
      if (action === 'code') setNotice(await api.issueCode(u.id));
      if (action === 'toggle') await api.updateUser(u.id, { disabled: !u.disabled });
      if (action === 'sign-out') await api.signOutUser(u.id);
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div>
      <PageHeader
        title="People"
        subtitle="Admins, teachers and students who can sign in to this Satyank."
        actions={
          <button type="button" className="btn btn-secondary" onClick={load} disabled={loading}>
            <RefreshCw size={16} className={loading ? 'spin' : undefined} aria-hidden="true" />
            {loading ? 'Refreshing…' : 'Refresh'}
          </button>
        }
      />

      {error && <Alert tone="danger">{error}</Alert>}
      {notice && <CodeNotice notice={notice} onClose={() => setNotice(null)} />}

      <AddPerson onCreated={(res) => { setNotice(res); load(); }} />

      <section className="card">
        <CardHeader
          title={`Accounts (${people.total})`}
          actions={<>
            <SegmentedControl options={ROLE_FILTERS} value={role} onChange={setRole} label="Show" />
            <SearchInput value={query} onChange={setQuery} placeholder="Search people" />
          </>}
        />
        {people.users.length === 0 && loading ? (
          <LoadingRow>Loading people…</LoadingRow>
        ) : people.users.length === 0 ? (
          <EmptyState icon={Users} title={query || role ? 'Nobody matches' : 'Nobody yet'}>
            {query || role ? 'Try another search or role.' : 'Add teachers and students above.'}
          </EmptyState>
        ) : (
          <div className="table-container">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Role</th>
                  <th>Status</th>
                  <th>Last sign-in</th>
                  <th><span className="visually-hidden">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {people.users.map((u) => {
                  const status = statusOf(u);
                  const self = u.id === me.id;
                  const busy = busyId === u.id;
                  return (
                    <tr key={u.id}>
                      <td>
                        <strong>{u.display_name}</strong>
                        <div className="cell-sub">{u.username}{u.email ? `, ${u.email}` : ''}</div>
                      </td>
                      <td>{ROLE_LABELS[u.role]}{u.is_owner ? ' (owner)' : ''}</td>
                      <td><span className={`badge badge-${status.tone}`}>{status.label}</span></td>
                      <td className="cell-sub" style={{ whiteSpace: 'nowrap' }}>
                        {u.last_login_at ? formatDateTime(u.last_login_at) : 'Never'}
                      </td>
                      <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                        <button type="button" className="btn btn-ghost btn-sm btn-icon" disabled={busy || u.disabled}
                          onClick={() => act(u, 'code')} aria-label={`New code for ${u.display_name}`}
                          title="New code (to set a password)">
                          <KeyRound size={16} aria-hidden="true" />
                        </button>
                        <button type="button" className="btn btn-ghost btn-sm btn-icon" disabled={busy}
                          onClick={() => act(u, 'sign-out')} aria-label={`Sign ${u.display_name} out everywhere`}
                          title="Sign out everywhere">
                          <LogOut size={16} aria-hidden="true" />
                        </button>
                        <button type="button" className={`btn btn-ghost btn-sm btn-icon${u.disabled ? '' : ' danger'}`}
                          disabled={busy || self || u.is_owner} onClick={() => act(u, 'toggle')}
                          aria-label={`${u.disabled ? 'Turn on' : 'Turn off'} ${u.display_name}`}
                          title={self ? "You can't turn off your own account" : u.disabled ? 'Turn on' : 'Turn off'}>
                          <Power size={16} aria-hidden="true" />
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <JoinCode />

      <SignInSetup />

      <section className="card">
        <CardHeader title="Recent sign-in activity" description="The last 50 events, newest first." />
        {events.length === 0 ? (
          <p className="cell-sub">Nothing yet.</p>
        ) : (
          <div className="table-container">
            <table className="data-table">
              <thead>
                <tr><th>When</th><th>Event</th><th>Account</th><th>From</th></tr>
              </thead>
              <tbody>
                {events.map((e) => (
                  <tr key={e.id}>
                    <td className="cell-sub" style={{ whiteSpace: 'nowrap' }}>{formatDateTime(e.at)}</td>
                    <td>
                      {EVENT_LABELS[e.event] || e.event}
                      {e.detail && <div className="cell-sub">{e.detail}</div>}
                    </td>
                    <td>{e.username || '–'}</td>
                    <td className="cell-sub">{e.ip || '–'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
