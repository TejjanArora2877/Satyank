import React, { useEffect, useState } from 'react';
import { Copy, Radio, Square, Wifi } from 'lucide-react';
import { API_BASE, apiFetch, handleResponse, isAbortError, postJson } from '../api';
import { Alert, LoadingRow, PageHeader } from '../components/ui';

const classroomApi = {
  status: async (signal) => handleResponse(await apiFetch(`${API_BASE}/admin/classroom`, { signal })),
  start: (body) => postJson('/admin/classroom/start', body),
  stop: () => postJson('/admin/classroom/stop', {}),
};

function CopyButton({ text, label }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch { /* it is on screen anyway */ }
  };
  return (
    <button type="button" className="btn btn-ghost btn-sm" onClick={copy} aria-label={`Copy the ${label}`}>
      <Copy size={14} aria-hidden="true" /> {copied ? 'Copied' : 'Copy'}
    </button>
  );
}

function Running({ status, onStop, busy }) {
  const [picked, setPicked] = useState(null);
  const main = status.addresses.includes(picked) ? picked : status.addresses[0];
  const others = status.addresses.filter((a) => a !== main);
  return (
    <section className="card stack classroom-live">
      <div className="flex-between">
        <h2 className="card-title"><Radio size={17} aria-hidden="true" /> Your classroom is open</h2>
        <button type="button" className="btn btn-secondary" disabled={busy} onClick={onStop}>
          <Square size={14} aria-hidden="true" /> {busy ? 'Stopping…' : 'Stop hosting'}
        </button>
      </div>
      {!main ? (
        <Alert tone="warning">This computer isn’t on a network: connect it to the lab’s Wi-Fi or cable, then stop and start hosting again.</Alert>
      ) : (
        <>
          <p className="muted">
            Students open the Satyank app, choose <strong>Individual</strong>, then <strong>I’m a student</strong>, and type:
          </p>
          <dl className="classroom-join">
            <div><dt>Address</dt><dd className="mono">{main}</dd><CopyButton text={main} label="address" /></div>
            <div><dt>Classroom code</dt><dd className="mono">{status.code}</dd><CopyButton text={status.code} label="classroom code" /></div>
          </dl>
          {others.length > 0 && (
            <div className="stack-sm">
              <p className="muted small">Students can’t reach it? This computer has other addresses (a VPN adds one). Show this one instead:</p>
              <div className="classroom-alternates">
                {others.map((a) => (
                  <button key={a} type="button" className="btn btn-ghost btn-sm mono" onClick={() => setPicked(a)}>{a}</button>
                ))}
              </div>
            </div>
          )}
        </>
      )}
      <ul className="rules-list">
        <li>Students sign in with the username and password, or the one-time code, from their class’s sign-in sheet.</li>
        <li>They type the address and classroom code once; the app remembers them. If the address changes, the code stays the same.</li>
        <li>They see only their own assignments. Your materials, grading and settings aren’t reachable from the network, and teacher accounts can’t sign in there.</li>
        <li>If Windows asks whether to allow Satyank on networks, allow <em>private</em> networks.</li>
        <li>Students lose the connection when you stop hosting or close Satyank; their saved work stays here.</li>
      </ul>
    </section>
  );
}

export default function ClassroomPage() {
  const [status, setStatus] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [port, setPort] = useState('');

  useEffect(() => {
    const c = new AbortController();
    classroomApi.status(c.signal).then((s) => { setStatus(s); setPort(String(s.port)); })
      .catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, []);

  const act = async (fn) => {
    setBusy(true);
    setError(null);
    try {
      setStatus(await fn());
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <PageHeader title="Host a classroom"
                  subtitle="Let students on your network join from their Satyank app: solve problems, take timed tests and hand in work." />
      {error && <Alert tone="danger">{error}</Alert>}
      {!status ? <LoadingRow>Loading…</LoadingRow> : status.running ? (
        <Running status={status} busy={busy} onStop={() => act(classroomApi.stop)} />
      ) : (
        <section className="card stack narrow-form">
          <h2 className="card-title"><Wifi size={17} aria-hidden="true" /> Open this computer to your class</h2>
          <p className="muted">Everything is still processed and stored on this computer. Students connect only while you host, and what they send is encrypted.</p>
          <div className="form-group">
            <label className="form-label" htmlFor="cl-port">Port</label>
            <input id="cl-port" type="number" min="1024" max="65535" className="form-input num-input" value={port}
                   onChange={(e) => setPort(e.target.value)} />
            <p className="form-hint">Change it only if another program uses {status.port}.</p>
          </div>
          <div className="submit-row">
            <button type="button" className="btn btn-primary" disabled={busy}
                    onClick={() => act(() => classroomApi.start({ port: parseInt(port, 10) || undefined }))}>
              <Wifi size={15} aria-hidden="true" /> {busy ? 'Starting…' : 'Start hosting'}
            </button>
          </div>
        </section>
      )}
    </div>
  );
}
