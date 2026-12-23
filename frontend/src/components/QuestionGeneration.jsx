import React from 'react';
import { Sparkles } from 'lucide-react';
import { Alert, StageText } from './ui';

// "69–74, 91" from a list of page numbers
function formatPages(pages) {
  const sorted = [...new Set(pages)].sort((a, b) => a - b);
  const parts = [];
  let i = 0;
  while (i < sorted.length) {
    let j = i;
    while (j + 1 < sorted.length && sorted[j + 1] === sorted[j] + 1) j += 1;
    parts.push(j > i ? `${sorted[i]}–${sorted[j]}` : String(sorted[i]));
    i = j + 1;
  }
  return parts.join(', ');
}

// "NLP Clark Wiley, pp. 69–74, 91; Other book, p. 3"
export function formatSources(sources) {
  const byTitle = new Map();
  (sources || []).forEach((s) => {
    if (!byTitle.has(s.document_title)) byTitle.set(s.document_title, []);
    if (s.page_number != null) byTitle.get(s.document_title).push(s.page_number);
  });
  return [...byTitle.entries()].map(([title, pages]) => {
    if (pages.length === 0) return title;
    const unique = new Set(pages);
    return `${title}, ${unique.size === 1 ? 'p.' : 'pp.'} ${formatPages(pages)}`;
  }).join('; ');
}

// A criterion row with no name and no description is an empty row the teacher added, not a criterion
export const isBlankCriterion = (c) => !String(c.name || '').trim() && !String(c.description || '').trim();
export const givenCriteria = (q) => q.criteria.filter((c) => !isBlankCriterion(c));

// The total marks a generation request uses: the criteria's sum when criteria with marks exist,
// otherwise the question's Marks box
export function generationMarks(q) {
  const given = givenCriteria(q);
  const sum = given.reduce((s, c) => s + (parseFloat(c.max_marks) || 0), 0);
  return given.length > 0 && sum > 0 ? sum : parseFloat(q.max_marks);
}

// Each criterion's warnings by criterion name, for the saved generation record: they are shown
// again when the assessment is opened later
export function criterionWarnings(q) {
  const out = {};
  q.criteria.forEach((c) => {
    const name = String(c.name || '').trim();
    if (name && (c.warnings || []).length > 0) out[name] = c.warnings;
  });
  return out;
}

// What a question still lacks. An uploaded paper's own gaps always count; `anyQuestion` also counts
// those of a question typed in by hand (the "Generate from textbook" tab)
export function missingParts(q, anyQuestion) {
  return {
    answer: !q.model_answer.trim() && Boolean(anyQuestion || q.needs_model_answer),
    rubric: givenCriteria(q).length === 0 && Boolean(anyQuestion || q.needs_rubric),
  };
}

export const NEEDS_TEXTBOOK = 'Upload a textbook in Reference materials first';

// Why the Generate button cannot be used right now, or null when it can. What has to be set up
// outside the form comes first, so nobody fills in a question before finding out.
export function generateBlockReason({ question, ollamaReady, hasReadyDocument }) {
  if (!hasReadyDocument) return NEEDS_TEXTBOOK;
  if (ollamaReady === false) return "Generation needs Ollama, which isn't running";
  if (!question.question_text.trim()) return 'Enter the question first';
  const complete = (c) => c.name.trim() && c.description.trim() && parseFloat(c.max_marks) > 0;
  if (!givenCriteria(question).every(complete)) {
    return 'Finish or remove the incomplete criterion first (it needs a name, a description and marks)';
  }
  if (!(parseFloat(generationMarks(question)) > 0)) return "Enter the question's total marks first";
  return null;
}

// Per-question panel: what is missing, the Generate button, the Marks box,
// progress, an error, and what was generated from where.
export default function QuestionGeneration({
  question,
  state,
  missing,
  scopeLabel,
  blockReason,
  onMarksChange,
  onGenerate,
  onSwitchToGenerate, // set on the "Upload my own" tab, which links to the other tab instead of generating
}) {
  const status = state?.status || 'idle';
  const busy = status === 'running' || status === 'queued';
  const noCriteria = givenCriteria(question).length === 0;
  const flagged = missing.answer || missing.rubric;
  const generation = question.generation;
  const generated = generation && (generation.model_answer === 'generated' || generation.rubric === 'generated');

  const mismatch = question.stated_marks != null && question.criteria.length > 0
    ? question.criteria.reduce((s, c) => s + (parseFloat(c.max_marks) || 0), 0)
    : null;
  const showMismatch = mismatch != null && Math.abs(mismatch - question.stated_marks) > 0.01;

  if (!flagged && !generated && !busy && !showMismatch) return null;

  const what = missing.answer && missing.rubric
    ? 'model answer or rubric'
    : missing.answer ? 'model answer' : 'rubric';
  // Only when the paper lacked all of it: the teacher may have cleared a part the paper did have
  const fromPaper = (!missing.answer || question.needs_model_answer) && (!missing.rubric || question.needs_rubric);
  // An error is about generating, so it goes with the button and with what it was meant to fill
  const error = flagged && !onSwitchToGenerate ? state?.error : null;
  const markId = `q-${question._key}-gen-marks`;
  const fmt = (n) => String(Number(Number(n).toFixed(2)));

  return (
    <div style={{ margin: '4px 0 14px' }}>
      {flagged && onSwitchToGenerate && !busy && (
        <Alert tone="warning">
          No {what} in the paper. Write it below, or{' '}
          <button type="button" className="text-link" onClick={onSwitchToGenerate}>generate it from the textbook</button>.
        </Alert>
      )}

      {flagged && !onSwitchToGenerate && (
        <>
          <Alert tone={fromPaper ? 'warning' : 'info'}>No {what} {fromPaper ? 'in the paper' : 'yet'}.</Alert>
          <div className="row" style={{ marginTop: 10, alignItems: 'flex-end', flexWrap: 'wrap', gap: 12 }}>
            {noCriteria && (
              <div className="form-group" style={{ marginBottom: 0, maxWidth: 140 }}>
                <label className="form-label" htmlFor={markId}>Marks</label>
                <input
                  id={markId}
                  type="number"
                  step="0.5"
                  min="0.5"
                  className="form-input"
                  value={question.max_marks}
                  onChange={(e) => onMarksChange(e.target.value)}
                  disabled={busy}
                />
              </div>
            )}
            <span title={blockReason || undefined} style={{ display: 'inline-flex' }}>
              <button
                type="button"
                className="btn btn-secondary"
                disabled={busy || Boolean(blockReason)}
                aria-disabled={busy || Boolean(blockReason)}
                onClick={onGenerate}
              >
                <Sparkles size={15} aria-hidden="true" />
                Generate from textbook
              </button>
            </span>
            <span className="muted" style={{ fontSize: 13 }}>uses: {scopeLabel}</span>
          </div>
          {blockReason && !busy && <p className="muted" style={{ margin: '6px 0 0', fontSize: 13 }}>{blockReason}.</p>}
        </>
      )}

      {status === 'queued' && <div style={{ marginTop: 10 }}><StageText>Waiting for the earlier questions…</StageText></div>}
      {status === 'running' && (
        <div style={{ marginTop: 10 }}>
          <StageText>Generating from the textbook. This can take a minute or two…</StageText>
        </div>
      )}
      {error && <div style={{ marginTop: 10 }}><Alert tone="danger">{error}</Alert></div>}

      {generated && (
        <div style={{ marginTop: 10 }}>
          {(generation.sources || []).length > 0 && (
            <Alert tone="info">
              Generated from {formatSources(generation.sources)}. Review before saving.
            </Alert>
          )}
          {(generation.uncovered_parts || []).map((part) => (
            <div key={part} style={{ marginTop: 8 }}>
              <Alert tone="warning">
                Not in the selected textbooks: &lsquo;{part}&rsquo; &mdash; write it yourself or remove it from the question.
              </Alert>
            </div>
          ))}
        </div>
      )}

      {showMismatch && (
        <div style={{ marginTop: 10 }}>
          <Alert tone="warning">
            The paper says {fmt(question.stated_marks)} marks; the rubric adds to {fmt(mismatch)}.
          </Alert>
        </div>
      )}
    </div>
  );
}
