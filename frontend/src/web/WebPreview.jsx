import React, { useEffect, useRef, useState } from 'react';
import { RotateCcw } from 'lucide-react';
import { BuildError, FRAME_PATH, VENDOR_PATH, buildDocument } from './build';

let vendor = null;
// React for React pages, fetched once (it is inlined into every page built)
function reactRuntime() {
  if (!vendor) {
    vendor = fetch(`${import.meta.env.BASE_URL}${VENDOR_PATH}`)
      .then((r) => (r.ok ? r.text() : Promise.reject(new Error('React isn’t available.'))))
      .catch((err) => { vendor = null; throw err; });
  }
  return vendor;
}

/**
 * The page built from `files`, in a sandboxed frame: scripts run, but the page can't reach
 * Satyank (no same-origin) or the network (the frame page's policy). The judge loads the very
 * same frame page with the very same builder, so what students see here is what is graded.
 */
export default function WebPreview({ files, template, height = 320 }) {
  const box = useRef(null);
  const frame = useRef(null);
  const [error, setError] = useState(null);
  const [log, setLog] = useState([]);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let live = true;
    const timer = setTimeout(async () => {
      let html;
      try {
        html = buildDocument(files, { template, reactRuntime: template === 'react' ? await reactRuntime() : '' });
        if (!live) return;
        setError(null);
      } catch (err) {
        if (live) setError(err instanceof BuildError ? err.message : `The page couldn’t be built: ${err.message}`);
        return;
      }
      setLog([]);
      // A fresh frame each time: nothing from the last version of the page is left behind
      const f = document.createElement('iframe');
      f.className = 'web-frame';
      f.title = 'Preview of your page';
      f.setAttribute('sandbox', 'allow-scripts allow-forms');
      const onMessage = (e) => {
        if (e.source !== f.contentWindow || !e.data) return;
        if (e.data.type === 'satyank-frame-ready') f.contentWindow.postMessage({ type: 'satyank-doc', html }, '*');
        else if (e.data.type === 'satyank-console') {
          setLog((l) => (l.length >= 200 ? l : [...l, { kind: String(e.data.kind), text: String(e.data.text) }]));
        }
      };
      window.addEventListener('message', onMessage);
      f.src = `${import.meta.env.BASE_URL}${FRAME_PATH}`;
      if (frame.current) frame.current.cleanup();
      box.current?.replaceChildren(f);
      frame.current = { el: f, cleanup: () => window.removeEventListener('message', onMessage) };
    }, 500);
    return () => { live = false; clearTimeout(timer); };
  }, [files, template, reload]);

  useEffect(() => () => frame.current?.cleanup(), []);

  const problems = log.filter((m) => m.kind === 'error').length;
  return (
    <div className="web-preview">
      <div className="web-preview-bar">
        <span className="web-preview-title">Preview</span>
        <span className="muted small">Updates as you type. The page can’t load anything from the internet.</span>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => setReload((n) => n + 1)} title="Load the page again">
          <RotateCcw size={14} aria-hidden="true" /> Reload
        </button>
      </div>
      {error && <p className="web-build-error mono" role="alert">{error}</p>}
      <div className="web-frame-box" ref={box} style={{ height }} />
      {log.length > 0 && (
        <details className="web-console" open={problems > 0}>
          <summary>Console{problems ? ` · ${problems} ${problems === 1 ? 'error' : 'errors'}` : ''}</summary>
          <pre className="mono">{log.map((m, i) => <div key={i} className={`web-log web-log-${m.kind}`}>{m.text}</div>)}</pre>
        </details>
      )}
    </div>
  );
}
