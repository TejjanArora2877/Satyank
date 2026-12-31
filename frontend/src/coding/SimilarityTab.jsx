import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ArrowLeft, ScanSearch } from 'lucide-react';
import { codingApi } from './codingApi';
import { Alert, LoadingRow, SegmentedControl, formatDateTime } from '../components/ui';

const LEVEL = {
  high: { label: 'High', tone: 'badge-danger' },
  medium: { label: 'Medium', tone: 'badge-warning' },
  low: { label: 'Low', tone: 'badge-neutral' },
};
const REVIEW = {
  open: { label: 'To review', tone: 'badge-neutral' },
  cleared: { label: 'Cleared', tone: 'badge-success' },
  concern: { label: 'Concern', tone: 'badge-danger' },
};
const pct = (x) => `${Math.round(x * 100)}%`;

// One side of the comparison: the program with its matching lines marked by region
function CodePane({ who, source, regions, side, active, paneRef }) {
  const lines = useMemo(() => source.replace(/\r\n?/g, '\n').split('\n'), [source]);
  const regionOf = useMemo(() => {
    const out = new Map();
    regions.forEach((r, i) => {
      for (let n = r[side][0]; n <= r[side][1]; n += 1) if (!out.has(n)) out.set(n, i);
    });
    return out;
  }, [regions, side]);
  return (
    <div className="sim-pane">
      <div className="sim-pane-head"><strong>{who.name || 'Unnamed'}</strong>
        <span className="muted small">{who.language}{who.filename ? ` · ${who.filename}` : ''} · {formatDateTime(who.created_at)}</span>
      </div>
      <pre className="sim-code" ref={paneRef} tabIndex={0} aria-label={`${who.name}’s code`}>
        {lines.map((text, i) => {
          const n = i + 1;
          const region = regionOf.get(n);
          return (
            <div key={n} data-line={n}
                 className={`sim-line${region != null ? ` sim-match sim-match-${region % 4}` : ''}${region != null && region === active ? ' sim-active' : ''}`}>
              <span className="sim-ln" aria-hidden="true">{n}</span>{text || ' '}
            </div>
          );
        })}
      </pre>
    </div>
  );
}

function PairView({ reportId, pairId, onBack, onReviewed }) {
  const [pair, setPair] = useState(null);
  const [error, setError] = useState(null);
  const [review, setReview] = useState('open');
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [active, setActive] = useState(null);
  const aRef = useRef(null);
  const bRef = useRef(null);

  useEffect(() => {
    const ctl = new AbortController();
    codingApi.similarityPair(reportId, pairId, ctl.signal).then((p) => {
      setPair(p); setReview(p.review); setNote(p.note || '');
    }).catch((err) => { if (err.name !== 'AbortError') setError(err.message); });
    return () => ctl.abort();
  }, [reportId, pairId]);

  const show = (i) => {
    setActive(i);
    const r = pair.regions[i];
    for (const [ref, side] of [[aRef, 'a'], [bRef, 'b']]) {
      const el = ref.current?.querySelector(`[data-line="${r[side][0]}"]`);
      if (el && ref.current) ref.current.scrollTop = el.offsetTop - ref.current.offsetTop - 24;
    }
  };

  const save = async () => {
    setSaving(true); setError(null); setSaved(false);
    try {
      const r = await codingApi.reviewSimilarity(reportId, pairId, { review, note });
      onReviewed(r);
      setSaved(true);
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving(false);
    }
  };

  if (!pair) return error ? <Alert tone="danger">{error}</Alert> : <LoadingRow>Loading the pair…</LoadingRow>;
  const lvl = LEVEL[pair.level];
  return (
    <div className="stack sim-pair">
      <div className="flex-between">
        <button type="button" className="btn btn-ghost btn-sm" onClick={onBack}><ArrowLeft size={14} aria-hidden="true" /> All pairs</button>
        <span className={`badge ${lvl.tone}`}>{lvl.label} · {pct(pair.score)}</span>
      </div>
      <p className="muted">
        {pct(pair.containment_a)} of {pair.a.name}’s code is also in {pair.b.name}’s, and {pct(pair.containment_b)} of {pair.b.name}’s is in {pair.a.name}’s
        ({pair.shared} matching fingerprints, after ignoring starter code and code most of the class shares).
      </p>
      {pair.regions.length > 0 && (
        <div className="sim-regions" aria-label="Matching parts">
          {pair.regions.map((r, i) => (
            <button key={i} type="button" className={`btn btn-ghost btn-sm sim-region sim-match-${i % 4}${active === i ? ' sim-active' : ''}`} onClick={() => show(i)}>
              Lines {r.a[0]}–{r.a[1]} ↔ {r.b[0]}–{r.b[1]}
            </button>
          ))}
        </div>
      )}
      <div className="sim-compare">
        <CodePane who={pair.a} source={pair.a.source} regions={pair.regions} side="a" active={active} paneRef={aRef} />
        <CodePane who={pair.b} source={pair.b.source} regions={pair.regions} side="b" active={active} paneRef={bRef} />
      </div>
      <section className="card stack sim-review">
        <h3 className="card-title">Your review</h3>
        <p className="muted small">Similar code isn’t proof of copying: shared ideas, a common textbook or a short problem can explain it. Marks don’t change whatever you choose.</p>
        <SegmentedControl label="Review" value={review} onChange={(v) => { setReview(v); setSaved(false); }}
                          options={[{ value: 'open', label: 'To review' }, { value: 'cleared', label: 'Cleared' }, { value: 'concern', label: 'Concern' }]} />
        <label className="form-label" htmlFor="sim-note">Note for yourself and other teachers of the class</label>
        <textarea id="sim-note" className="form-textarea" rows={2} maxLength={2000} value={note}
                  onChange={(e) => { setNote(e.target.value); setSaved(false); }} placeholder="What you found or decided" />
        {error && <Alert tone="danger">{error}</Alert>}
        <div><button type="button" className="btn btn-primary btn-sm" disabled={saving} onClick={save}>{saved ? 'Saved' : 'Save the review'}</button></div>
      </section>
    </div>
  );
}

// Similarity checks for one problem at a time. scope is { assignment_id } or { assessment_id }.
export default function SimilarityTab({ scope, problems }) {
  const [problemId, setProblemId] = useState(problems[0]?.problem_id || null);
  const [report, setReport] = useState(undefined);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(null);
  const query = useMemo(() => (problemId ? { problem_id: problemId, ...scope } : null), [problemId, scope]);

  const load = useCallback(async (signal) => {
    if (!query) return;
    setReport(undefined); setError(null);
    try {
      setReport((await codingApi.similarity(query, signal)).report);
    } catch (err) {
      if (err.name !== 'AbortError') setError(err.message);
    }
  }, [query]);
  useEffect(() => {
    const ctl = new AbortController();
    load(ctl.signal);
    setOpen(null);
    return () => ctl.abort();
  }, [load]);

  const check = async () => {
    setBusy(true); setError(null);
    try {
      setReport(await codingApi.checkSimilarity(query));
      setOpen(null);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  const reviewed = (r) => setReport((rep) => ({ ...rep, pairs: rep.pairs.map((p) => (p.id === r.id ? { ...p, ...r } : p)) }));

  if (!problems.length) return <p className="muted">Add a problem first: checks compare the code handed in for one problem.</p>;
  if (open && report) {
    return <PairView reportId={report.id} pairId={open} onBack={() => setOpen(null)} onReviewed={reviewed} />;
  }
  const s = report?.summary;
  const toReview = report ? report.pairs.filter((p) => p.review === 'open').length : 0;
  return (
    <div className="stack">
      <div className="flex-between sim-toolbar">
        {problems.length > 1 ? (
          <div className="sim-problem">
            <label className="form-label" htmlFor="sim-problem">Problem</label>
            <select id="sim-problem" className="form-select" value={problemId} onChange={(e) => setProblemId(e.target.value)}>
              {problems.map((p) => <option key={p.problem_id} value={p.problem_id}>{p.key ? `${p.key}. ` : ''}{p.title}</option>)}
            </select>
          </div>
        ) : <strong>{problems[0].title}</strong>}
        <button type="button" className="btn btn-primary btn-sm" disabled={busy || report === undefined} onClick={check}>
          <ScanSearch size={14} aria-hidden="true" /> {busy ? 'Checking…' : report ? 'Check again' : 'Check similarity'}
        </button>
      </div>
      <p className="muted small">
        Compares each student’s latest code for this problem. Renamed variables, changed numbers, comments and spacing don’t hide copying;
        starter code, and code most of the class shares, is ignored. It points out pairs to look at and never changes marks.
      </p>
      {error && <Alert tone="danger">{error}</Alert>}
      {report === undefined && !error && <LoadingRow>Loading…</LoadingRow>}
      {report === null && <p className="muted">Not checked yet.</p>}
      {report && (
        <>
          <p className="muted small">
            Checked {formatDateTime(report.created_at)} · {s.compared} of {s.submissions} students compared
            {s.too_short ? ` · ${s.too_short} too short to compare (${s.too_short_students.join(', ')})` : ''}
            {s.pairs_found > s.pairs_listed ? ` · showing the ${s.pairs_listed} most similar of ${s.pairs_found} pairs` : ''}
          </p>
          {s.reference_matches.map((m) => (
            <Alert key={m.submission_id} tone="warning">
              {m.student}’s code matches your solution “{m.solution}” ({pct(m.share)} of it). Check that the solution hasn’t been shared.
            </Alert>
          ))}
          {report.pairs.length === 0 ? (
            <p className="muted">No similar pairs: nobody’s code is more than {pct(report.settings.report_min_score)} like anyone else’s.</p>
          ) : (
            <>
              <p className="muted small">{report.pairs.length} {report.pairs.length === 1 ? 'pair' : 'pairs'}, {toReview} to review.</p>
              <div className="table-container">
                <table className="data-table compact-table">
                  <thead>
                    <tr><th>Students</th><th>Similarity</th><th>Review</th><th aria-label="Actions" /></tr>
                  </thead>
                  <tbody>
                    {report.pairs.map((p) => (
                      <tr key={p.id}>
                        <td><span className="sim-names">{p.a.name} <span className="muted">and</span> {p.b.name}</span>
                          {p.a.language !== p.b.language && <span className="muted small"> · {p.a.language} and {p.b.language}</span>}</td>
                        <td><span className={`badge ${LEVEL[p.level].tone}`}>{LEVEL[p.level].label} · {pct(p.score)}</span></td>
                        <td><span className={`badge ${REVIEW[p.review].tone}`} title={p.note || undefined}>{REVIEW[p.review].label}</span></td>
                        <td className="cell-actions"><button type="button" className="btn btn-secondary btn-sm" onClick={() => setOpen(p.id)}>Compare</button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </>
      )}
    </div>
  );
}
