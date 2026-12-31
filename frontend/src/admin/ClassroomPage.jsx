import React, { useEffect, useState } from 'react';
import { Copy, Lock, Radio, Square, Wifi } from 'lucide-react';
import QRCode from 'qrcode';
import { API_BASE, apiFetch, handleResponse, isAbortError, postJson } from '../api';
import { Alert, LoadingRow, PageHeader, Switch } from '../components/ui';

const classroomApi = {
  status: async (signal) => handleResponse(await apiFetch(`${API_BASE}/admin/classroom`, { signal })),
  start: (body) => postJson('/admin/classroom/start', body),
  stop: () => postJson('/admin/classroom/stop', {}),
};

function QrCode({ url }) {
  const [src, setSrc] = useState(null);
  useEffect(() => {
    let live = true;
    QRCode.toDataURL(url, { margin: 1, width: 220, errorCorrectionLevel: 'M' }).then((d) => { if (live) setSrc(d); });
    return () => { live = false; };
  }, [url]);
  return src ? <img className="classroom-qr" src={src} alt={`QR code for ${url}`} width={220} height={220} /> : null;
}

function Running({ status, onStop, busy }) {
  const [copied, setCopied] = useState(false);
  const [picked, setPicked] = useState(null);
  const main = status.urls.includes(picked) ? picked : status.urls[0];
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(main);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch { /* the address is on screen anyway */ }
  };
  return (
    <section className="card stack classroom-live">
      <div className="flex-between">
        <h2 className="card-title"><Radio size={17} aria-hidden="true" /> Your classroom is open</h2>
        <button type="button" className="btn btn-secondary" disabled={busy} onClick={onStop}>
          <Square size={14} aria-hidden="true" /> Stop hosting
        </button>
      </div>
      {!main ? (
        <Alert tone="warning">This computer isn’t on a network: connect it to the lab’s Wi-Fi or cable, then stop and start hosting again.</Alert>
      ) : (
        <div className="classroom-address">
          <QrCode url={main} />
          <div className="stack">
            <p className="muted">Students open this address in a browser on the same network:</p>
            <p className="classroom-url mono">{main}</p>
            <div><button type="button" className="btn btn-ghost btn-sm" onClick={copy}><Copy size={14} aria-hidden="true" /> {copied ? 'Copied' : 'Copy the address'}</button></div>
            {status.urls.length > 1 && (
              <div className="stack-sm">
                <p className="muted small">Students can’t reach it? This computer has other addresses (a VPN adds one). Show the QR code for:</p>
                <div className="classroom-alternates">
                  {status.urls.filter((u) => u !== main).map((u) => (
                    <button key={u} type="button" className="btn btn-ghost btn-sm mono" onClick={() => setPicked(u)}>{u}</button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
      <ul className="rules-list">
        <li>Students sign in with the username and password, or the one-time code, from their class’s sign-in sheet.</li>
        <li>They see only their own assignments. Your materials, grading and settings aren’t reachable from the network, and teacher accounts can’t sign in there.</li>
        {status.https && (
          <li>
            The first time, each browser warns that the certificate isn’t trusted: it was made by this computer, not a company.
            Choose <em>Advanced</em> and continue. To be sure it’s yours, its fingerprint (SHA-256) is
            <span className="mono fingerprint"> {status.fingerprint}</span>.
          </li>
        )}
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
  const [https, setHttps] = useState(true);
  const [port, setPort] = useState('');

  useEffect(() => {
    const c = new AbortController();
    classroomApi.status(c.signal).then((s) => { setStatus(s); setHttps(s.https); setPort(String(s.port)); })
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
                  subtitle="Let students on the lab network use Satyank on this computer: solve problems, take timed tests and hand in work." />
      {error && <Alert tone="danger">{error}</Alert>}
      {!status ? <LoadingRow>Loading…</LoadingRow> : status.running ? (
        <Running status={status} busy={busy} onStop={() => act(classroomApi.stop)} />
      ) : (
        <section className="card stack narrow-form">
          <h2 className="card-title"><Wifi size={17} aria-hidden="true" /> Open this computer to your class</h2>
          <p className="muted">Everything is still processed and stored on this computer. Students connect only while you host.</p>
          <Switch id="cl-https" checked={https} onChange={setHttps} title="Use HTTPS"
                  description={https ? 'Recommended: passwords and code are encrypted on the network.'
                    : 'Passwords and code cross the network unencrypted. Use only on a network you trust.'} />
          <div className="form-group">
            <label className="form-label" htmlFor="cl-port">Port</label>
            <input id="cl-port" type="number" min="1024" max="65535" className="form-input num-input" value={port}
                   onChange={(e) => setPort(e.target.value)} />
            <p className="form-hint">Change it only if another program uses {status.port}.</p>
          </div>
          {!https && <Alert tone="warning">Without HTTPS, anyone on the network can read what students send.</Alert>}
          <div className="submit-row">
            <button type="button" className="btn btn-primary" disabled={busy}
                    onClick={() => act(() => classroomApi.start({ https, port: parseInt(port, 10) || undefined }))}>
              {https ? <Lock size={15} aria-hidden="true" /> : <Wifi size={15} aria-hidden="true" />} {busy ? 'Starting…' : 'Start hosting'}
            </button>
          </div>
        </section>
      )}
    </div>
  );
}
