import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Archive, Check, FileUp, GraduationCap, KeyRound, Plus, School, Trash2, TriangleAlert, UserPlus, X } from 'lucide-react';
import { api, isAbortError } from '../api';
import { useAuth } from '../auth/AuthContext';
import ConfirmModal from '../components/ConfirmModal';
import { Alert, EmptyState, LoadingRow, PageHeader, SearchInput, Switch, formatDateTime } from '../components/ui';
import { classesApi } from './classesApi';
import SignInSheet from './SignInSheet';

const ACTION_LABELS = {
  new: { label: 'New account', tone: 'badge-primary' },
  existing: { label: 'Has an account', tone: 'badge-success' },
  in_class: { label: 'Already in class', tone: 'badge-neutral' },
  error: { label: 'Not added', tone: 'badge-danger' },
};

function memberStatus(m) {
  if (m.disabled) return <span className="badge badge-danger">Turned off</span>;
  if (!m.signed_up) return <span className="badge badge-warning">Not signed up</span>;
  return <span className="badge badge-success">Signed up</span>;
}

// Codes come back from an import or "Make codes": they become a sign-in sheet
function codesFromRows(rows) {
  return rows.filter((r) => r.code).map((r) => ({
    user: { id: r.user_id, display_name: r.name, username: r.planned_username }, roll_no: r.roll_no, code: r.code,
  }));
}

function NewClass({ onCreated, onCancel }) {
  const [name, setName] = useState('');
  const [section, setSection] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onCreated(await classesApi.create({ name: name.trim(), section: section.trim() }));
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  };
  return (
    <section className="card detail-card">
      <div className="detail-head"><div><h2 className="detail-title">New class</h2>
        <p className="detail-sub">Then add students one by one, from a CSV file, or from Google Classroom or Teams.</p></div></div>
      <form className="detail-body narrow-form" onSubmit={submit}>
        {error && <Alert tone="danger">{error}</Alert>}
        <div className="form-group">
          <label className="form-label" htmlFor="nc-name">Name</label>
          <input id="nc-name" className="form-input" value={name} maxLength={120} required autoFocus
                 placeholder="Data structures, 2nd year" onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="nc-section">Section (optional)</label>
          <input id="nc-section" className="form-input" value={section} maxLength={60} placeholder="CSE-A"
                 onChange={(e) => setSection(e.target.value)} />
        </div>
        <div className="submit-row">
          <button type="button" className="btn btn-secondary" onClick={onCancel}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy || !name.trim()}>{busy ? 'Creating…' : 'Create class'}</button>
        </div>
      </form>
    </section>
  );
}

function AddStudent({ cls, onDone, onCodes }) {
  const [form, setForm] = useState({ name: '', roll_no: '', email: '' });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await classesApi.addStudent(cls.id, { ...form, email: form.email.trim() || null });
      onDone(res.class);
      if (res.row.code) onCodes(codesFromRows([res.row]));
      setForm({ name: '', roll_no: '', email: '' });
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="inset stack" onSubmit={submit}>
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="form-row-3">
        <div className="form-group">
          <label className="form-label" htmlFor="as-name">Name</label>
          <input id="as-name" className="form-input" value={form.name} maxLength={120} required autoFocus
                 onChange={(e) => setForm({ ...form, name: e.target.value })} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="as-roll">Roll number</label>
          <input id="as-roll" className="form-input" value={form.roll_no} maxLength={40}
                 onChange={(e) => setForm({ ...form, roll_no: e.target.value })} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="as-email">Email (optional)</label>
          <input id="as-email" className="form-input" type="email" value={form.email} maxLength={254}
                 onChange={(e) => setForm({ ...form, email: e.target.value })} />
        </div>
      </div>
      <p className="form-hint">If someone already has an account with this email, they are added to the class. Otherwise Satyank makes a student account with a one-time code.</p>
      <div className="submit-row">
        <button type="submit" className="btn btn-primary btn-sm" disabled={busy || !form.name.trim()}>{busy ? 'Adding…' : 'Add student'}</button>
      </div>
    </form>
  );
}

function RosterPreview({ preview, busy, onImport, onCancel, title }) {
  const counts = preview.counts || {};
  const adding = (counts.new || 0) + (counts.existing || 0);
  return (
    <div className="inset stack">
      <div className="flex-between">
        <div>
          <strong>{title}</strong>
          <div className="muted form-hint">
            {counts.new || 0} new {counts.new === 1 ? 'account' : 'accounts'} · {counts.existing || 0} existing · {counts.in_class || 0} already in the class
            {counts.error ? ` · ${counts.error} can't be added` : ''}
          </div>
        </div>
        <div className="page-actions">
          <button type="button" className="btn btn-ghost btn-sm" onClick={onCancel}>Cancel</button>
          <button type="button" className="btn btn-primary btn-sm" onClick={onImport} disabled={busy || (!adding && !counts.in_class)}>
            {busy ? 'Importing…' : `Import ${adding} ${adding === 1 ? 'student' : 'students'}`}
          </button>
        </div>
      </div>
      <div className="table-container roster-preview">
        <table className="data-table compact-table">
          <thead><tr><th>Roll</th><th>Name</th><th>Username</th><th>Result</th></tr></thead>
          <tbody>
            {preview.rows.map((r) => (
              <tr key={r.line}>
                <td className="mono">{r.roll_no}</td>
                <td>{r.name || <span className="muted">No name (row {r.line})</span>}{r.email && <div className="cell-sub">{r.email}</div>}</td>
                <td className="mono">{r.planned_username || ''}</td>
                <td>
                  <span className={`badge ${ACTION_LABELS[r.action]?.tone || 'badge-neutral'}`}>{ACTION_LABELS[r.action]?.label || r.action}</span>
                  {r.action === 'error' && <div className="cell-sub">{r.message}</div>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function SchoolRoster({ cls, onPreview }) {
  const [connections, setConnections] = useState(null);
  const [provider, setProvider] = useState('');
  const [classes, setClasses] = useState(null);
  const [classId, setClassId] = useState('');
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.getConnections().then((r) => {
      const connected = (r.connectors || []).filter((c) => c.connected);
      setConnections(connected);
      setProvider(cls.provider && connected.some((c) => c.provider === cls.provider) ? cls.provider : connected[0]?.provider || '');
    }).catch(() => setConnections([]));
  }, [cls.provider]);
  useEffect(() => {
    if (!provider) return undefined;
    const c = new AbortController();
    setClasses(null);
    api.getSchoolClasses(provider, c.signal).then((r) => {
      setClasses(r.classes || []);
      setClassId(provider === cls.provider && cls.external_id ? cls.external_id : (r.classes?.length === 1 ? r.classes[0].id : ''));
    }).catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, [provider, cls.provider, cls.external_id]);

  if (!connections) return <LoadingRow>Checking your school connections…</LoadingRow>;
  if (!connections.length) {
    return <p className="muted form-hint">Connect Google Classroom or Microsoft Teams under Connect your school to bring in a class list.</p>;
  }
  const load = async () => {
    setBusy(true);
    setError(null);
    try {
      const name = classes.find((x) => x.id === classId)?.name || '';
      const body = { provider, class_id: classId, class_name: name };
      onPreview(await classesApi.schoolRoster(cls.id, { ...body, dry_run: true }), body);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="stack">
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="inline-form">
        <select className="form-select" aria-label="Platform" value={provider} onChange={(e) => setProvider(e.target.value)}>
          {connections.map((c) => <option key={c.provider} value={c.provider}>{c.name || c.provider}</option>)}
        </select>
        <select className="form-select" aria-label="School class" value={classId} disabled={!classes} onChange={(e) => setClassId(e.target.value)}>
          <option value="">{classes ? 'Choose a class…' : 'Loading classes…'}</option>
          {(classes || []).map((c) => <option key={c.id} value={c.id}>{c.name}{c.section ? ` (${c.section})` : ''}</option>)}
        </select>
        <button type="button" className="btn btn-secondary btn-sm" onClick={load} disabled={busy || !classId}>{busy ? 'Loading…' : 'Preview students'}</button>
      </div>
    </div>
  );
}

function Teachers({ cls, onChanged }) {
  const [username, setUsername] = useState('');
  const [error, setError] = useState(null);
  const teachers = cls.members.filter((m) => m.class_role === 'teacher');
  const add = async (e) => {
    e.preventDefault();
    setError(null);
    try {
      onChanged(await classesApi.addTeacher(cls.id, username.trim()));
      setUsername('');
    } catch (err) {
      setError(err.message);
    }
  };
  const remove = async (m) => {
    setError(null);
    try {
      onChanged(await classesApi.removeMember(cls.id, m.user_id));
    } catch (err) {
      setError(err.message);
    }
  };
  return (
    <section className="stack">
      <h3 className="section-title">Teachers</h3>
      {error && <Alert tone="danger">{error}</Alert>}
      <ul className="chip-list">
        {teachers.map((m) => (
          <li key={m.user_id} className="person-chip">
            <span>{m.display_name} <span className="muted">({m.username}){m.user_id === cls.owner_id ? ' · owner' : ''}</span></span>
            {cls.can_manage && m.user_id !== cls.owner_id && (
              <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label={`Remove ${m.display_name}`} onClick={() => remove(m)}>
                <X size={13} aria-hidden="true" />
              </button>
            )}
          </li>
        ))}
      </ul>
      {cls.can_manage && (
        <form className="inline-form" onSubmit={add}>
          <input className="form-input" aria-label="Teacher's username" placeholder="Another teacher's username" value={username}
                 onChange={(e) => setUsername(e.target.value)} maxLength={64} />
          <button type="submit" className="btn btn-secondary btn-sm" disabled={!username.trim()}>Add teacher</button>
        </form>
      )}
    </section>
  );
}

// Students who ask to join (backend/app/services/join_requests.py)
export const REQUESTS_CHANGED = 'satyank:join-requests';

function JoinRequests({ cls, onChanged }) {
  const { mode } = useAuth();
  const [list, setList] = useState(null);
  const [schoolCode, setSchoolCode] = useState(null);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback((signal) => classesApi.requests(cls.id, signal).then((r) => setList(r.requests))
    .catch((err) => { if (!isAbortError(err)) setError(err.message); }), [cls.id]);
  useEffect(() => {
    const c = new AbortController();
    load(c.signal);
    if (mode === 'enterprise') classesApi.waiting(c.signal).then((r) => setSchoolCode(r.school_code)).catch(() => {});
    const timer = setInterval(() => { if (!document.hidden) load(c.signal); }, 20000);
    return () => { c.abort(); clearInterval(timer); };
  }, [load, mode]);

  const act = async (key, fn) => {
    setBusy(key);
    setError(null);
    try {
      onChanged(await fn());
      await load();
      window.dispatchEvent(new Event(REQUESTS_CHANGED));
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(null);
    }
  };
  const how = mode === 'individual' ? 'Students on your network can find this class and ask, with your classroom code.'
    : schoolCode ? `Students ask with the school’s join code, ${schoolCode}.`
      : 'Signed-in students can ask. For students without an account, an admin turns on a join code under People.';

  return (
    <section className="stack">
      <h3 className="section-title">Requests to join{list?.length ? ` (${list.length})` : ''}</h3>
      {error && <Alert tone="danger">{error}</Alert>}
      {list?.length > 0 && (
        <ul className="plain-list request-list">
          {list.map((r) => (
            <li key={r.id}>
              <span className="record-text">
                <span className="record-name">{r.display_name}{r.roll_no && <span className="muted"> · {r.roll_no}</span>}</span>
                <span className="record-meta">{r.username} · {r.has_account ? 'has an account' : 'new account'} · asked {formatDateTime(r.created_at)}</span>
              </span>
              <button type="button" className="btn btn-ghost btn-sm" disabled={busy === r.id} aria-label={`Decline ${r.display_name}`}
                      onClick={() => act(r.id, () => classesApi.decide(cls.id, r.id, false))}>Decline</button>
              <button type="button" className="btn btn-primary btn-sm" disabled={busy === r.id} aria-label={`Approve ${r.display_name}`}
                      onClick={() => act(r.id, () => classesApi.decide(cls.id, r.id, true))}><Check size={14} aria-hidden="true" /> Approve</button>
            </li>
          ))}
        </ul>
      )}
      <Switch id="cls-requests" checked={cls.accepts_requests} disabled={busy === 'switch'} title="Accept requests" description={how}
              onChange={(on) => act('switch', () => classesApi.update(cls.id, { accepts_requests: on }))} />
    </section>
  );
}

function ClassDetail({ id, onChanged, onDeleted }) {
  const { user } = useAuth();
  const [cls, setCls] = useState(null);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [panel, setPanel] = useState(null);          // add | csv | school
  const [preview, setPreview] = useState(null);      // { result, run }
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState([]);
  const [sheet, setSheet] = useState(null);
  const [query, setQuery] = useState('');
  const [confirm, setConfirm] = useState(null);      // 'delete' | member
  const [editing, setEditing] = useState(false);
  const [names, setNames] = useState({ name: '', section: '' });
  const fileRef = useRef(null);

  const show = useCallback((c) => { setCls(c); onChanged(c); }, [onChanged]);

  useEffect(() => {
    const c = new AbortController();
    classesApi.get(id, c.signal).then(setCls).catch((err) => { if (!isAbortError(err)) setError(err.message); });
    return () => c.abort();
  }, [id]);

  const students = useMemo(() => (cls?.members || []).filter((m) => m.class_role === 'student'), [cls]);
  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return students.filter((m) => !q || [m.display_name, m.username, m.roll_no, m.email].some((x) => (x || '').toLowerCase().includes(q)));
  }, [students, query]);

  const run = async (fn, after) => {
    setBusy(true);
    setError(null);
    try {
      const res = await fn();
      after?.(res);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const previewCsv = (file) => run(() => classesApi.roster(id, file, true), (result) => {
    setPreview({ result, title: `${file.name}`, apply: () => classesApi.roster(id, file, false) });
  });
  const previewSchool = (result, body) => setPreview({
    result, title: `From ${body.provider === 'classroom' ? 'Google Classroom' : 'Microsoft Teams'}: ${body.class_name}`,
    apply: () => classesApi.schoolRoster(id, { ...body, dry_run: false }),
  });
  const importNow = () => run(preview.apply, async (result) => {
    const fresh = await classesApi.get(id);
    show(fresh);
    setPreview(null);
    setPanel(null);
    if (fileRef.current) fileRef.current.value = '';
    const codes = codesFromRows(result.rows);
    const n = (count, one, many) => `${count} ${count === 1 ? one : many}`;
    setNotice(`Imported: ${n(result.counts.new || 0, 'new account', 'new accounts')}, ${result.counts.existing || 0} existing.`
      + (result.counts.error ? ` ${n(result.counts.error, "row wasn't", "rows weren't")} added.` : ''));
    if (codes.length) setSheet(codes);
  });

  const makeCodes = () => run(() => classesApi.codes(id, selected), (res) => {
    setSelected([]);
    setSheet(res.codes);
  });

  if (error && !cls) return <section className="card"><Alert tone="danger">{error}</Alert></section>;
  if (!cls) return <section className="card"><LoadingRow>Loading the class…</LoadingRow></section>;

  const allChecked = visible.length > 0 && visible.every((m) => selected.includes(m.user_id));

  return (
    <section className="card detail-card">
      <div className="detail-head">
        {editing ? (
          <form className="inline-form" onSubmit={(e) => { e.preventDefault(); run(() => classesApi.update(id, names), (c) => { show(c); setEditing(false); }); }}>
            <input className="form-input" aria-label="Class name" value={names.name} maxLength={120} onChange={(e) => setNames({ ...names, name: e.target.value })} />
            <input className="form-input" aria-label="Section" value={names.section} maxLength={60} placeholder="Section" onChange={(e) => setNames({ ...names, section: e.target.value })} />
            <button type="submit" className="btn btn-primary btn-sm" disabled={busy || !names.name.trim()}>Save</button>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEditing(false)}>Cancel</button>
          </form>
        ) : (
          <div style={{ minWidth: 0 }}>
            <h2 className="detail-title">{cls.name}{cls.archived && <span className="badge badge-neutral"> Archived</span>}</h2>
            <p className="detail-sub">
              {cls.section ? `${cls.section} · ` : ''}{cls.students} {cls.students === 1 ? 'student' : 'students'}
              {cls.external_name && ` · linked to ${cls.provider === 'classroom' ? 'Classroom' : 'Teams'}: ${cls.external_name}`}
            </p>
          </div>
        )}
        {!editing && (
          <div className="page-actions">
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => { setNames({ name: cls.name, section: cls.section }); setEditing(true); }}>Rename</button>
            <button type="button" className="btn btn-ghost btn-sm" disabled={busy} title={cls.archived ? 'Bring the class back' : 'Hide the class from the list'}
                    onClick={() => run(() => classesApi.update(id, { archived: !cls.archived }), show)}>
              <Archive size={14} aria-hidden="true" /> {cls.archived ? 'Unarchive' : 'Archive'}
            </button>
            {cls.can_manage && (
              <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label="Delete the class" title="Delete the class" onClick={() => setConfirm('delete')}>
                <Trash2 size={15} aria-hidden="true" />
              </button>
            )}
          </div>
        )}
      </div>
      <div className="detail-body stack">
        {error && <Alert tone="danger">{error}</Alert>}
        {notice && <Alert tone="success" action={<button type="button" className="btn btn-ghost btn-sm" onClick={() => setNotice(null)}>Done</button>}>{notice}</Alert>}

        <JoinRequests cls={cls} onChanged={show} />

        <div className="section-bar">
          <h3 className="section-title">Students</h3>
          <div className="page-actions">
            <button type="button" className="btn btn-secondary btn-sm" aria-pressed={panel === 'add'} onClick={() => setPanel(panel === 'add' ? null : 'add')}>
              <UserPlus size={14} aria-hidden="true" /> Add student
            </button>
            <input ref={fileRef} type="file" accept=".csv,.txt,.tsv" hidden onChange={(e) => e.target.files?.[0] && previewCsv(e.target.files[0])} />
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => fileRef.current?.click()} disabled={busy}>
              <FileUp size={14} aria-hidden="true" /> Import CSV
            </button>
            {user?.manages_all && (
              <button type="button" className="btn btn-secondary btn-sm" aria-pressed={panel === 'school'} onClick={() => setPanel(panel === 'school' ? null : 'school')}>
                <School size={14} aria-hidden="true" /> From your school
              </button>
            )}
          </div>
        </div>
        {panel === 'add' && <AddStudent cls={cls} onDone={show} onCodes={setSheet} />}
        {panel === 'school' && !preview && <SchoolRoster cls={cls} onPreview={previewSchool} />}
        {preview && <RosterPreview preview={preview.result} title={preview.title} busy={busy} onImport={importNow}
                                   onCancel={() => { setPreview(null); if (fileRef.current) fileRef.current.value = ''; }} />}
        {!preview && panel !== 'add' && students.length === 0 && (
          <p className="muted form-hint">
            A CSV needs a Name column; Roll no and Email are used when present. A file without a header is read as roll number, name, email.
          </p>
        )}

        {students.length > 0 && (
          <>
            <div className="flex-between">
              {students.length > 8 ? <SearchInput value={query} onChange={setQuery} placeholder="Search students" /> : <span />}
              <button type="button" className="btn btn-secondary btn-sm" onClick={makeCodes} disabled={!selected.length || busy}
                      title="New one-time codes replace earlier ones">
                <KeyRound size={14} aria-hidden="true" /> {selected.length ? `Make codes for ${selected.length}` : 'Select students to make codes'}
              </button>
            </div>
            <div className="table-container">
              <table className="data-table compact-table">
                <thead>
                  <tr>
                    <th><input type="checkbox" aria-label="Select every student shown" checked={allChecked}
                               onChange={(e) => setSelected(e.target.checked ? visible.map((m) => m.user_id) : [])} /></th>
                    <th>Roll</th><th>Name</th><th>Username</th><th>Status</th><th><span className="visually-hidden">Remove</span></th>
                  </tr>
                </thead>
                <tbody>
                  {visible.map((m) => (
                    <tr key={m.user_id}>
                      <td><input type="checkbox" aria-label={`Select ${m.display_name}`} checked={selected.includes(m.user_id)}
                                 onChange={(e) => setSelected(e.target.checked ? [...selected, m.user_id] : selected.filter((x) => x !== m.user_id))} /></td>
                      <td className="mono">{m.roll_no}</td>
                      <td>{m.display_name}{m.email && <div className="cell-sub">{m.email}</div>}</td>
                      <td className="mono">{m.username}</td>
                      <td>{memberStatus(m)}{m.last_login_at && <div className="cell-sub">Last in {formatDateTime(m.last_login_at)}</div>}</td>
                      <td>
                        <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-label={`Remove ${m.display_name} from the class`}
                                onClick={() => setConfirm(m)}>
                          <X size={14} aria-hidden="true" />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}

        <Teachers cls={cls} onChanged={show} />
      </div>

      {sheet && <SignInSheet classTitle={cls.name} codes={sheet} onClose={() => setSheet(null)} />}
      {confirm === 'delete' && (
        <ConfirmModal title={`Delete “${cls.name}”?`} confirmLabel="Delete class" icon={TriangleAlert} busy={busy}
                      onCancel={() => setConfirm(null)}
                      onConfirm={() => run(() => classesApi.remove(id), () => onDeleted(id))}>
          The students keep their accounts and their work. Only the class and its list go.
        </ConfirmModal>
      )}
      {confirm && confirm !== 'delete' && (
        <ConfirmModal title={`Remove ${confirm.display_name} from the class?`} confirmLabel="Remove" icon={TriangleAlert} busy={busy}
                      onCancel={() => setConfirm(null)}
                      onConfirm={() => run(() => classesApi.removeMember(id, confirm.user_id), (c) => { show(c); setConfirm(null); })}>
          Their account stays, with any other classes and their work.
        </ConfirmModal>
      )}
    </section>
  );
}

export default function ClassesPage() {
  const [list, setList] = useState(null);
  const [error, setError] = useState(null);
  const [selected, setSelected] = useState(null);
  const [creating, setCreating] = useState(false);
  const [archived, setArchived] = useState(false);

  const refresh = useCallback(async () => {
    try {
      setList(await classesApi.list(archived));
    } catch (err) {
      setError(err.message);
    }
  }, [archived]);
  useEffect(() => {
    refresh();
    window.addEventListener(REQUESTS_CHANGED, refresh);
    return () => window.removeEventListener(REQUESTS_CHANGED, refresh);
  }, [refresh]);

  const onChanged = useCallback((c) => {
    setList((l) => (l || []).map((x) => (x.id === c.id ? { ...x, name: c.name, section: c.section, students: c.students, archived: c.archived } : x)));
  }, []);

  return (
    <div>
      <PageHeader title="Classes" subtitle="Your students, with their roll numbers and Satyank accounts."
                  actions={<button type="button" className="btn btn-primary" onClick={() => { setCreating(true); setSelected(null); }}>
                    <Plus size={16} aria-hidden="true" /> New class</button>} />
      {error && <Alert tone="danger">{error}</Alert>}
      <div className="split">
        <aside className="card list-card" aria-label="Classes">
          <div className="list-card-head">
            <h2 className="card-title">Your classes</h2>
            <p className="card-description">
              {list ? `${list.length} ${archived ? 'including archived' : 'in total'}` : ' '}
              {' · '}
              <button type="button" className="link-button" onClick={() => setArchived((a) => !a)}>{archived ? 'Hide archived' : 'Show archived'}</button>
            </p>
          </div>
          <div className="list-scroll">
            {!list ? <LoadingRow>Loading…</LoadingRow> : list.length === 0 ? (
              <EmptyState icon={GraduationCap} title="No classes yet">Create one and add its students.</EmptyState>
            ) : list.map((c) => (
              <div key={c.id} className={`record-row${selected === c.id ? ' selected' : ''}`}>
                <button type="button" className="record-open" aria-current={selected === c.id ? 'true' : undefined}
                        onClick={() => { setSelected(c.id); setCreating(false); }}>
                  <span className="record-status idle"><GraduationCap size={17} aria-hidden="true" /></span>
                  <span className="record-text">
                    <span className="record-name">{c.name}</span>
                    <span className="record-meta">{c.section ? `${c.section} · ` : ''}{c.students} {c.students === 1 ? 'student' : 'students'}{c.requests > 0 ? ` · ${c.requests} waiting to join` : ''}{c.archived ? ' · archived' : ''}</span>
                  </span>
                </button>
              </div>
            ))}
          </div>
        </aside>
        {creating ? (
          <NewClass onCancel={() => setCreating(false)} onCreated={async (c) => { await refresh(); setCreating(false); setSelected(c.id); }} />
        ) : selected ? (
          <ClassDetail key={selected} id={selected} onChanged={onChanged}
                       onDeleted={(id) => { setSelected(null); setList((l) => l.filter((x) => x.id !== id)); }} />
        ) : (
          <section className="card">
            <EmptyState icon={GraduationCap} title="Choose a class">
              Students in a class sign in with their own accounts: one-time codes from a printed sheet, or your
              organization's Google or Microsoft sign-in.
            </EmptyState>
          </section>
        )}
      </div>
    </div>
  );
}
