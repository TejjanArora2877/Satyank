import React, { useMemo, useState } from 'react';
import { FilePlus, X } from 'lucide-react';
import CodeEditor from '../coding/CodeEditor';
import WebPreview from './WebPreview';

const EDITOR = { html: 'html', htm: 'html', css: 'css', js: 'javascript', jsx: 'jsx', ts: 'typescript', tsx: 'tsx', json: 'json', svg: 'html' };
const NAME = /^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}\.(html|htm|css|js|jsx|ts|tsx|json|svg|txt|md)$/;
const MAX_FILES = 16;
const FIRST = ['index.html', 'App.jsx', 'App.tsx', 'main.jsx'];

// The source of a web problem is a JSON bundle {"files": {...}}; anything else is one file
export function parseBundle(value, template) {
  try {
    const data = JSON.parse(value || '');
    if (data && typeof data.files === 'object' && data.files) return data.files;
  } catch { /* one file */ }
  return { [template === 'react' ? 'App.jsx' : 'index.html']: value || '' };
}

const order = (names) => [...names].sort((a, b) => {
  const fa = FIRST.indexOf(a); const fb = FIRST.indexOf(b);
  if (fa !== fb) return (fa < 0 ? 99 : fa) - (fb < 0 ? 99 : fb);
  return a.localeCompare(b);
});

/**
 * The files of a web page, each in its own tab, with the live preview below. value and
 * onChange carry the JSON bundle, so the rest of Satyank treats it like any other source.
 */
export default function WebEditor({
  value, onChange, template = 'html', resetKey, readOnly = false, preview = true, minHeight = 260, maxHeight = 480,
  onRun, onSubmit, blockPaste, onActivity,
}) {
  const [files, setFiles] = useState(() => parseBundle(value, template));
  const [loadedKey, setLoadedKey] = useState(resetKey);
  const names = useMemo(() => order(Object.keys(files)), [files]);
  const [active, setActive] = useState(names[0]);
  const [adding, setAdding] = useState(false);
  const [newName, setNewName] = useState('');
  const [nameError, setNameError] = useState(null);

  // Other content opened by the parent (another language, an old submission)
  if (resetKey !== loadedKey) {
    const next = parseBundle(value, template);
    setLoadedKey(resetKey);
    setFiles(next);
    setActive(order(Object.keys(next))[0]);
  }
  const current = files[active] != null ? active : names[0];

  const update = (next) => {
    setFiles(next);
    onChange?.(JSON.stringify({ files: next }));
  };
  const add = (e) => {
    e.preventDefault();
    const name = newName.trim();
    if (!NAME.test(name)) { setNameError('Use letters, digits, - or _ and a web file type, like about.html or utils.js.'); return; }
    if (files[name] != null) { setNameError('There’s already a file with that name.'); return; }
    if (names.length >= MAX_FILES) { setNameError(`A page can have up to ${MAX_FILES} files.`); return; }
    update({ ...files, [name]: '' });
    setActive(name); setAdding(false); setNewName(''); setNameError(null);
  };
  const remove = (name) => {
    const next = { ...files };
    delete next[name];
    update(next);
    if (active === name) setActive(order(Object.keys(next))[0]);
  };
  const ext = (current || '').split('.').pop().toLowerCase();

  return (
    <div className="web-editor stack-sm">
      <div className="web-files" role="tablist" aria-label="Files">
        {names.map((n) => (
          <span key={n} className={`web-file${n === current ? ' active' : ''}`}>
            <button type="button" role="tab" aria-selected={n === current} className="web-file-tab mono" onClick={() => setActive(n)}>{n}</button>
            {!readOnly && names.length > 1 && n === current && (
              <button type="button" className="web-file-close" aria-label={`Delete ${n}`} title={`Delete ${n}`} onClick={() => remove(n)}><X size={12} aria-hidden="true" /></button>
            )}
          </span>
        ))}
        {!readOnly && !adding && names.length < MAX_FILES && (
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setAdding(true)}><FilePlus size={14} aria-hidden="true" /> Add a file</button>
        )}
        {adding && (
          <form className="web-add" onSubmit={add}>
            <label className="visually-hidden" htmlFor="web-new-file">New file name</label>
            <input id="web-new-file" className="form-input form-input-sm mono" autoFocus value={newName} placeholder="about.html"
                   onChange={(e) => { setNewName(e.target.value); setNameError(null); }}
                   onKeyDown={(e) => { if (e.key === 'Escape') { setAdding(false); setNameError(null); } }} />
            <button type="submit" className="btn btn-secondary btn-sm">Add</button>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => { setAdding(false); setNameError(null); }}>Cancel</button>
          </form>
        )}
      </div>
      {nameError && <p className="form-error small" role="alert">{nameError}</p>}
      {current != null && (
        <CodeEditor key={`${loadedKey}:${current}`} value={files[current]} language={EDITOR[ext] || ''} resetKey={`${loadedKey}:${current}`} readOnly={readOnly}
                    onChange={(text) => update({ ...files, [current]: text })} minHeight={minHeight} maxHeight={maxHeight}
                    onRun={onRun} onSubmit={onSubmit} blockPaste={blockPaste} onActivity={onActivity}
                    ariaLabel={`${current} editor`} />
      )}
      {preview && <WebPreview files={files} template={template} />}
    </div>
  );
}
