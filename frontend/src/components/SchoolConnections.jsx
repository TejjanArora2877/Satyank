import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  ChevronRight,
  CircleCheck,
  Copy,
  GraduationCap,
  LogIn,
  RefreshCw,
  Unplug,
  Users,
} from 'lucide-react';
import { api, isAbortError } from '../api';
import { Alert, CardHeader, LoadingRow, PageHeader, formatDateTime } from './ui';

const SIGN_IN_POLL_MS = 2000;
const SIGN_IN_WAIT_MS = 10 * 60 * 1000; // a pending sign-in expires on the server after 10 minutes

// What each connector page says. The steps are written for a teacher, the
// "blocked" and "advanced" parts for whoever looks after the school's accounts.
const PROVIDERS = {
  classroom: {
    name: 'Google Classroom',
    icon: GraduationCap,
    vendor: 'Google',
    blurb: 'Import the answers students turned in to a Classroom assignment, grade them here, then fill in draft grades.',
    steps: [
      'Click Sign in with Google. A new browser tab opens.',
      'Choose the school Google account you teach with.',
      'Google lists what Satyank may do. Click Allow.',
      'The tab says Google Classroom is connected. Close it and come back here.',
    ],
    reads: 'The classes you teach, their students’ names, the work turned in to an assignment, and the files attached to it.',
    writes: 'Draft grades, only when you click Send grades. Students see nothing until you return the work in Classroom. Google allows this only for assignments that Satyank created; for others, download the CSV.',
    blockedTitle: 'If Google says Satyank is blocked or unverified',
    blocked: (status) => (
      <>
        <p>Ask your school’s Google Workspace admin to allow Satyank in the Admin console:
          Security → Access and data control → API controls → Manage third-party app access.
          They add the app by its client ID and set it to Trusted.</p>
        {status.client_id && <CopyField label="Client ID" value={status.client_id} />}
      </>
    ),
    advancedSteps: [
      'In Google Cloud console, create a project and enable the Google Classroom API and the Google Drive API.',
      'Set up the OAuth consent screen. Choose Internal so only your school’s accounts can use it.',
      'Create an OAuth client ID of type Desktop app.',
      'Paste its client ID and client secret below.',
    ],
    needsSecret: true,
    needsTenant: false,
  },
  teams: {
    name: 'Microsoft Teams',
    icon: Users,
    vendor: 'Microsoft',
    blurb: 'Import the files students handed in to a Teams assignment, grade them here, then fill in their points.',
    steps: [
      'Click Sign in with Microsoft. A new browser tab opens.',
      'Choose your school Microsoft 365 account.',
      'Accept the permissions. If it says Need admin approval, see below.',
      'The tab says Microsoft Teams is connected. Close it and come back here.',
    ],
    reads: 'The classes you teach, their members’ names, the submissions handed in to an assignment, and their files.',
    writes: 'Points, only when you click Send grades. Students see them after you return the work in Teams.',
    blockedTitle: 'If Microsoft says Need admin approval',
    blocked: (status) => (
      <>
        <p>Your school’s IT admin approves Satyank once, and then every teacher at the school can sign in.
          Send them this link:</p>
        {status.admin_consent_url
          ? <CopyField label="Admin approval link" value={status.admin_consent_url} />
          : <p className="muted">The link appears once an app ID is set up.</p>}
      </>
    ),
    advancedSteps: [
      'In the Microsoft Entra admin center, open App registrations and register a new app for accounts in your organization only.',
      'Under Authentication, add the platform Mobile and desktop applications with the redirect URI shown below.',
      'Under API permissions, add the delegated Microsoft Graph permissions EduAssignments.ReadWrite, EduRoster.ReadBasic, Files.Read.All, User.Read and offline_access, then grant admin consent.',
      'Paste the Application (client) ID and the Directory (tenant) ID below.',
    ],
    needsSecret: false,
    needsTenant: true,
  },
};

export default function SchoolConnections() {
  const [provider, setProvider] = useState(null);
  const [connectors, setConnectors] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const load = useCallback(async (signal) => {
    try {
      const res = await api.getConnections(signal);
      setConnectors(res.connectors || []);
      setError(null);
    } catch (err) {
      if (!isAbortError(err)) setError(err.message || 'Could not load the connections.');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load]);

  if (provider) {
    return (
      <ConnectorPage
        provider={provider}
        onBack={() => {
          setProvider(null);
          load();
        }}
      />
    );
  }

  return (
    <div>
      <PageHeader
        title="Connect your school"
        subtitle="Optional. Sign in to Google Classroom or Microsoft Teams to grade the answers students turned in there, and send the grades back."
      />
      {error && <Alert tone="danger">{error}</Alert>}
      {loading && connectors.length === 0 ? (
        <LoadingRow>Loading connections…</LoadingRow>
      ) : (
        <div className="connector-grid">
          {connectors.map((c) => {
            const info = PROVIDERS[c.provider];
            if (!info) return null;
            const Icon = info.icon;
            return (
              <button
                key={c.provider}
                type="button"
                className="card connector-card"
                onClick={() => setProvider(c.provider)}
              >
                <span className="connector-icon"><Icon size={22} aria-hidden="true" /></span>
                <span className="connector-text">
                  <span className="card-title">{info.name}</span>
                  <span className="card-description">{info.blurb}</span>
                  <span className="connector-status">
                    {c.connected ? (
                      <span className="badge badge-success">
                        <CircleCheck size={13} aria-hidden="true" />
                        Connected as {c.account_label}
                      </span>
                    ) : (
                      <span className="badge badge-neutral">Not connected</span>
                    )}
                  </span>
                </span>
                <ChevronRight size={18} className="connector-chevron" aria-hidden="true" />
              </button>
            );
          })}
        </div>
      )}
      <p className="form-hint">
        Answers are downloaded to this computer and graded here, as with a ZIP upload. Satyank keeps the
        sign-in in this computer’s secure credential store, and Disconnect removes it.
      </p>
    </div>
  );
}

function ConnectorPage({ provider, onBack }) {
  const info = PROVIDERS[provider];
  const [status, setStatus] = useState(null);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [waiting, setWaiting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [classes, setClasses] = useState(null);
  const [classesError, setClassesError] = useState(null);
  const waitTimer = useRef(null);

  const loadStatus = useCallback(async (signal) => {
    try {
      const s = await api.getConnection(provider, signal);
      setStatus(s);
      return s;
    } catch (err) {
      if (!isAbortError(err)) setError(err.message || 'Could not load this connection.');
      return null;
    }
  }, [provider]);

  useEffect(() => {
    const controller = new AbortController();
    loadStatus(controller.signal);
    return () => {
      controller.abort();
      clearTimeout(waitTimer.current);
    };
  }, [loadStatus]);

  // The classes found, as proof the connection works
  const connected = status?.connected;
  useEffect(() => {
    if (!connected) {
      setClasses(null);
      return undefined;
    }
    const controller = new AbortController();
    setClassesError(null);
    api.getSchoolClasses(provider, controller.signal)
      .then((res) => setClasses(res.classes || []))
      .catch((err) => {
        if (!isAbortError(err)) setClassesError(err.message || 'Could not load your classes.');
      });
    return () => controller.abort();
  }, [provider, connected]);

  const stopWaiting = () => {
    clearTimeout(waitTimer.current);
    setWaiting(false);
  };

  const handleSignIn = async () => {
    setError(null);
    setNotice(null);
    // Opened during the click, so pop-up blockers allow it; the address follows below
    const tab = window.open('', '_blank');
    try {
      const { auth_url: authUrl } = await api.startSignIn(provider);
      if (tab) {
        tab.opener = null;
        tab.location.href = authUrl;
      } else {
        window.location.href = authUrl;
        return;
      }
    } catch (err) {
      tab?.close();
      setError(err.message || 'Sign-in could not start.');
      return;
    }

    setWaiting(true);
    const started = Date.now();
    const poll = async () => {
      const s = await loadStatus();
      if (s?.connected) {
        setWaiting(false);
        setNotice(`${info.name} is connected.`);
        return;
      }
      if (Date.now() - started > SIGN_IN_WAIT_MS) {
        setWaiting(false);
        setError('The sign-in wasn’t finished. Click Sign in to try again.');
        return;
      }
      waitTimer.current = setTimeout(poll, SIGN_IN_POLL_MS);
    };
    waitTimer.current = setTimeout(poll, SIGN_IN_POLL_MS);
  };

  const handleDisconnect = async () => {
    setError(null);
    setNotice(null);
    try {
      setBusy(true);
      setStatus(await api.disconnect(provider));
      setNotice(`${info.name} is disconnected. Imported batches and their grades stay in Satyank.`);
    } catch (err) {
      setError(err.message || 'Disconnecting failed.');
    } finally {
      setBusy(false);
    }
  };

  const Icon = info.icon;

  return (
    <div>
      <PageHeader
        title={info.name}
        subtitle={info.blurb}
        onBack={onBack}
        backLabel="Back to Connect your school"
      />

      {error && <Alert tone="danger">{error}</Alert>}
      {notice && <Alert tone="success">{notice}</Alert>}

      {!status ? (
        <LoadingRow>Loading…</LoadingRow>
      ) : (
        <>
          <section className="card">
            {status.connected ? (
              <>
                <CardHeader
                  title={<span className="row" style={{ gap: 8 }}><Icon size={18} aria-hidden="true" />Connected</span>}
                  description={`Signed in as ${status.account_label} since ${formatDateTime(status.connected_at)}.`}
                  actions={
                    <button type="button" className="btn btn-secondary btn-sm" onClick={handleDisconnect} disabled={busy}>
                      <Unplug size={15} aria-hidden="true" />
                      Disconnect
                    </button>
                  }
                />
                <div className="inset">
                  <div className="form-label">Classes you teach</div>
                  {classesError ? (
                    <p className="form-error">{classesError}</p>
                  ) : classes === null ? (
                    <LoadingRow>Loading your classes…</LoadingRow>
                  ) : classes.length === 0 ? (
                    <p className="muted">No active classes were found for this account.</p>
                  ) : (
                    <div className="row" style={{ gap: 6 }}>
                      {classes.map((c) => (
                        <span key={c.id} className="badge badge-neutral">
                          {c.name}{c.section ? ` · ${c.section}` : ''}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
                <p className="form-hint" style={{ marginTop: 12 }}>
                  To grade an assignment, open Grade answers and choose From Classroom / Teams.
                </p>
              </>
            ) : (
              <>
                <CardHeader title="Sign in" description={`Use your school ${info.vendor} account. It takes about a minute.`} />
                <ol className="steps">
                  {info.steps.map((step) => <li key={step}>{step}</li>)}
                </ol>
                {!status.configured && (
                  <Alert tone="warning">
                    This copy of Satyank has no {info.vendor} app ID yet. Ask your school’s IT team to set one up
                    under “Use your school’s own app” below.
                  </Alert>
                )}
                <div className="submit-row">
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={handleSignIn}
                    disabled={!status.configured || waiting}
                  >
                    {waiting ? <span className="spinner" aria-hidden="true" /> : <LogIn size={16} aria-hidden="true" />}
                    {waiting ? 'Waiting for the sign-in…' : `Sign in with ${info.vendor}`}
                  </button>
                  {waiting && (
                    <button type="button" className="btn btn-ghost btn-sm" onClick={stopWaiting}>
                      Cancel
                    </button>
                  )}
                </div>
              </>
            )}
          </section>

          <section className="card">
            <CardHeader title="What Satyank can do" />
            <dl className="meta-grid">
              <div><dt>Reads</dt><dd>{info.reads}</dd></div>
              <div><dt>Writes</dt><dd>{info.writes}</dd></div>
            </dl>
          </section>

          <details className="disclosure" style={{ marginBottom: 14 }}>
            <summary>
              <ChevronRight size={15} aria-hidden="true" />
              {info.blockedTitle}
            </summary>
            <div className="disclosure-body stack" style={{ gap: 10 }}>
              {info.blocked(status)}
            </div>
          </details>

          <SchoolAppSettings provider={provider} info={info} status={status} onChange={(s) => {
            setStatus(s);
            setNotice(s.uses_school_app
              ? 'Your school’s app is saved. Sign in again to use it.'
              : `Back to Satyank’s own ${info.vendor} app. Sign in again to use it.`);
          }} />
        </>
      )}
    </div>
  );
}

function SchoolAppSettings({ provider, info, status, onChange }) {
  const [clientId, setClientId] = useState(status.school_client_id || '');
  const [clientSecret, setClientSecret] = useState('');
  const [tenant, setTenant] = useState(status.school_tenant || '');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  // Azure ignores the port of a localhost redirect URI, so it is registered without one
  const registeredRedirect = provider === 'teams'
    ? status.redirect_uri.replace(/^http:\/\/localhost:\d+/, 'http://localhost')
    : status.redirect_uri;

  const save = async (e) => {
    e.preventDefault();
    setError(null);
    try {
      setSaving(true);
      const payload = { client_id: clientId.trim() };
      if (info.needsSecret) payload.client_secret = clientSecret.trim();
      if (info.needsTenant) payload.tenant = tenant.trim() || null;
      onChange(await api.setSchoolApp(provider, payload));
      setClientSecret('');
    } catch (err) {
      setError(err.message || 'Saving failed.');
    } finally {
      setSaving(false);
    }
  };

  const reset = async () => {
    setError(null);
    try {
      setSaving(true);
      onChange(await api.clearSchoolApp(provider));
      setClientId('');
      setTenant('');
    } catch (err) {
      setError(err.message || 'Removing failed.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <details className="disclosure">
      <summary>
        <ChevronRight size={15} aria-hidden="true" />
        Use your school’s own app (for IT teams)
      </summary>
      <form className="disclosure-body stack" style={{ gap: 12 }} onSubmit={save}>
        <p>Schools that prefer their own {info.vendor} app, or whose admin requires it, can enter it here.
          Saving signs out the current account.</p>
        <ol className="steps">
          {info.advancedSteps.map((step) => <li key={step}>{step}</li>)}
        </ol>
        {provider === 'teams' && <CopyField label="Redirect URI" value={registeredRedirect} />}
        {error && <p className="form-error">{error}</p>}
        <div className="form-group" style={{ marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${provider}-client-id`}>
            {provider === 'teams' ? 'Application (client) ID' : 'Client ID'}
          </label>
          <input id={`${provider}-client-id`} className="form-input" value={clientId}
            onChange={(e) => setClientId(e.target.value)} autoComplete="off" spellCheck="false" />
        </div>
        {info.needsSecret && (
          <div className="form-group" style={{ marginBottom: 0 }}>
            <label className="form-label" htmlFor={`${provider}-client-secret`}>Client secret</label>
            <input id={`${provider}-client-secret`} className="form-input" type="password" value={clientSecret}
              onChange={(e) => setClientSecret(e.target.value)} autoComplete="off"
              placeholder={status.uses_school_app ? 'Saved. Enter it again to change the app.' : ''} />
          </div>
        )}
        {info.needsTenant && (
          <div className="form-group" style={{ marginBottom: 0 }}>
            <label className="form-label" htmlFor={`${provider}-tenant`}>Directory (tenant) ID</label>
            <input id={`${provider}-tenant`} className="form-input" value={tenant}
              onChange={(e) => setTenant(e.target.value)} autoComplete="off" spellCheck="false" />
          </div>
        )}
        <div className="row">
          <button type="submit" className="btn btn-primary btn-sm"
            disabled={saving || !clientId.trim() || (info.needsSecret && !clientSecret.trim())}>
            Save app
          </button>
          {status.uses_school_app && (
            <button type="button" className="btn btn-secondary btn-sm" onClick={reset} disabled={saving}>
              <RefreshCw size={14} aria-hidden="true" />
              Use Satyank’s app instead
            </button>
          )}
        </div>
      </form>
    </details>
  );
}

function CopyField({ label, value }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };
  return (
    <div className="copy-field">
      <span className="form-label">{label}</span>
      <div className="copy-field-row">
        <code>{value}</code>
        <button type="button" className="btn btn-secondary btn-sm" onClick={copy}>
          <Copy size={14} aria-hidden="true" />
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
    </div>
  );
}
