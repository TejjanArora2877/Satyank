import React, { useState } from 'react';
import {
  BookOpen,
  Check,
  ChevronRight,
  CircleAlert,
  Copy,
  TriangleAlert,
  X,
} from 'lucide-react';
import { Alert, ProgressBar, StatusBadge, formatMark, percentOf, scoreBand } from './index';

const MATH_STATUS = {
  equivalent: { Icon: Check, sign: '≡', tone: 'pass' },
  equivalent_value_unit_issue: { Icon: TriangleAlert, sign: '≈', tone: 'warn' },
  not_equivalent: { Icon: X, sign: '≠', tone: 'fail' },
};

/** How each expected equation or number was matched: "y = ax + b ≡ y = mx + c · a→m, b→c". */
function MathChecks({ checks }) {
  if (!checks || checks.length === 0) return null;
  return (
    <ul className="math-checks" aria-label="Checked as maths">
      {checks.map((c, i) => {
        const s = MATH_STATUS[c.status] || MATH_STATUS.not_equivalent;
        const mapping = Object.entries(c.mapping || {}).map(([k, v]) => `${k}→${v}`).join(', ');
        const conflicting = (c.conflicting_answers || []).length
          ? `also wrote ${c.conflicting_answers.join(', ')} (flagged for review)`
          : '';
        const detail = [mapping, c.status === 'equivalent' && !mapping ? c.note : '', c.status !== 'equivalent' ? c.note : '', conflicting]
          .filter(Boolean)
          .join(' · ');
        return (
          <li key={i} className={`math-check math-${s.tone}`}>
            <s.Icon size={14} aria-hidden="true" />
            <span>
              <code>{c.student_text || '—'}</code> {s.sign} <code>{c.reference_text}</code>
              {detail && <span className="math-detail"> · {detail}</span>}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

/** One rubric criterion: "Name: 4.5/5", why, what was missing or contradicted, feedback. */
export function CriterionFeedback({ crit }) {
  const band = scoreBand(percentOf(crit.awarded_marks, crit.max_marks));
  const missing = crit.awarded_marks < crit.max_marks ? crit.missing_concepts || [] : [];
  const contradictions = crit.contradictions_detected || [];

  return (
    <article className="criterion">
      <div className="criterion-head">
        <h4 className="criterion-name">
          {crit.criterion_name}:{' '}
          <span className={`marks score-${band}`}>
            {formatMark(crit.awarded_marks)}/{formatMark(crit.max_marks)}
          </span>
        </h4>
      </div>
      {crit.reason && <p className="criterion-reason">{crit.reason}</p>}
      <MathChecks checks={crit.math_checks} />

      {(contradictions.length > 0 || missing.length > 0) && (
        <div className="criterion-notes">
          {contradictions.length > 0 && (
            <div className="note note-fail">
              <CircleAlert size={15} aria-hidden="true" />
              <div>
                <strong>Contradicts the reference</strong>
                <ul>
                  {contradictions.map((c, i) => <li key={i}>{c}</li>)}
                </ul>
              </div>
            </div>
          )}
          {missing.length > 0 && (
            <div className="note note-warn">
              <TriangleAlert size={15} aria-hidden="true" />
              <div>
                <strong>Missing or incomplete</strong>
                <ul>
                  {missing.map((m, i) => <li key={i}>{m}</li>)}
                </ul>
              </div>
            </div>
          )}
        </div>
      )}

      {crit.feedback ? (
        <p className="criterion-feedback">{crit.feedback}</p>
      ) : (
        <p className="criterion-feedback empty">No written feedback: graded in score-only mode.</p>
      )}
    </article>
  );
}

function QuestionBlock({ q }) {
  const band = scoreBand(percentOf(q.awarded_marks, q.max_marks));
  return (
    <section className="question-block">
      <div className="question-block-head">
        <div style={{ minWidth: 0 }}>
          <span className="badge badge-neutral" style={{ marginBottom: 6 }}>Question {q.question_order}</span>
          <h4>{q.question_text}</h4>
        </div>
        <span className={`score-${band}`} style={{ fontWeight: 700, whiteSpace: 'nowrap' }}>
          {formatMark(q.awarded_marks)}/{formatMark(q.max_marks)}
        </span>
      </div>

      {q.student_answer_slice ? (
        <details className="disclosure" style={{ margin: '8px 0 4px' }}>
          <summary>
            <ChevronRight size={15} aria-hidden="true" />
            Answer matched to this question ({q.student_answer_slice.split(/\s+/).filter(Boolean).length} words)
          </summary>
          <div className="disclosure-body answer-text">{q.student_answer_slice}</div>
        </details>
      ) : (
        <p className="note note-fail" style={{ margin: '8px 0 4px' }}>
          <CircleAlert size={15} aria-hidden="true" />
          No answer to this question was found in the submission.
        </p>
      )}

      {q.question_feedback && <p className="prose" style={{ marginTop: 8 }}>{q.question_feedback}</p>}

      {(q.criterion_breakdown || []).map((crit, i) => (
        <CriterionFeedback key={i} crit={crit} />
      ))}
    </section>
  );
}

/** Plain-text version of the feedback, for pasting into a report or LMS. */
export function feedbackAsText(result) {
  const lines = [];
  if (result.overall_feedback) lines.push(result.overall_feedback, '');
  const blocks = result.question_results && result.question_results.length > 1
    ? result.question_results.flatMap((q) => [
        { heading: `Question ${q.question_order}: ${formatMark(q.awarded_marks)}/${formatMark(q.max_marks)}` },
        ...(q.criterion_breakdown || []),
      ])
    : result.criterion_breakdown || [];
  for (const b of blocks) {
    if (b.heading) {
      lines.push(b.heading);
      continue;
    }
    lines.push(`${b.criterion_name}: ${formatMark(b.awarded_marks)}/${formatMark(b.max_marks)}`);
    if (b.feedback) lines.push(b.feedback);
    lines.push('');
  }
  return lines.join('\n').trim();
}

/**
 * Copy text to the clipboard. navigator.clipboard exists only on secure pages (HTTPS or
 * localhost); a school server opened as http://10.0.0.5:5173 is not one, so there the text
 * is copied from a hidden textarea instead. Resolves true when the text was copied.
 */
async function copyText(text) {
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // fall through to the textarea, e.g. when the browser denies clipboard access
    }
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.top = '-1000px';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  document.body.removeChild(area);
  return ok;
}

export function CopyFeedbackButton({ result }) {
  const [state, setState] = useState('idle'); // idle | copied | failed
  const copy = async () => {
    const ok = await copyText(feedbackAsText(result));
    setState(ok ? 'copied' : 'failed');
    setTimeout(() => setState('idle'), ok ? 1800 : 4000);
  };
  return (
    <>
      <button
        type="button"
        className="btn btn-secondary btn-sm"
        onClick={copy}
        title={state === 'failed' ? 'This browser blocked copying. Select the feedback and press Ctrl+C.' : undefined}
      >
        {state === 'copied' ? <Check size={15} aria-hidden="true" /> : <Copy size={15} aria-hidden="true" />}
        {state === 'copied' ? 'Copied' : state === 'failed' ? 'Could not copy' : 'Copy feedback'}
      </button>
      <span className="sr-only" role="status">
        {state === 'copied' ? 'Feedback copied' : state === 'failed' ? 'Could not copy the feedback. Select it and press Ctrl+C.' : ''}
      </span>
    </>
  );
}

/**
 * The body of a graded answer: score, review flags, overall feedback, every criterion,
 * the reference passages and how it was graded. Works for a stored record and a batch row.
 */
export default function GradeDetail({ result, showOverall = true }) {
  const {
    total_score,
    max_score,
    percentage,
    requires_teacher_review,
    review_reasons,
    overall_feedback,
    criterion_breakdown,
    question_results,
    citations,
    provenance,
  } = result;

  const pct = percentage ?? percentOf(total_score, max_score);
  const band = scoreBand(pct);
  // same threshold as before the redesign: a zero or under 30% gets the note on reference passages
  const lowOrIrrelevant = total_score === 0 || pct < 30;
  const multi = question_results && question_results.length > 1;
  const criteria = criterion_breakdown || [];

  return (
    <>
      <div className="score-summary">
        <div className="score-big">
          <span className={`score-${band}`}>{formatMark(total_score)}</span>
          <span className="of"> / {formatMark(max_score)}</span>
        </div>
        <div className="score-bar">
          <div className="score-bar-label">
            <span>Total score</span>
            <span>{pct.toFixed(1)}%</span>
          </div>
          <ProgressBar value={pct} tone={band} label="Total score" />
        </div>
        <StatusBadge status={requires_teacher_review ? 'review' : 'verified'} />
      </div>

      {requires_teacher_review && (
        <Alert tone="warning" title="Check this before releasing the mark">
          {review_reasons && review_reasons.length > 0 ? (
            <ul>{review_reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
          ) : (
            'The reference material was thin for this answer, or statements in it were flagged as contradictory.'
          )}
        </Alert>
      )}

      {showOverall && (
        <section className="detail-section">
          <h3 className="section-title">Overall feedback</h3>
          {overall_feedback ? (
            <p className="prose">{overall_feedback}</p>
          ) : (
            <p className="criterion-feedback empty" style={{ marginTop: 0 }}>
              No written feedback: graded in score-only mode.
            </p>
          )}
        </section>
      )}

      <section className="detail-section">
        <h3 className="section-title">
          {multi ? 'Marks by question' : 'Marks by criterion'}{' '}
          <span className="muted">({multi ? question_results.length : criteria.length})</span>
        </h3>
        {multi
          ? question_results.map((q, i) => <QuestionBlock key={q.question_id || i} q={q} />)
          : criteria.map((crit, i) => <CriterionFeedback key={i} crit={crit} />)}
      </section>

      {citations && (
        <section className="detail-section">
          <h3 className="section-title">
            Reference passages used <span className="muted">({citations.length})</span>
          </h3>
          <p className="criterion-reason" style={{ marginBottom: 12 }}>
            Passages retrieved from your reference material as reference context for the rubric and
            model answer. They show what the grading relied on, not proof that the answer is correct.
          </p>
          {lowOrIrrelevant && citations.length > 0 && (
            <div style={{ marginBottom: 12 }}>
              <Alert tone="info">
                These passages ground the rubric for this assessment. Their presence does not support
                incorrect or unrelated statements in the answer.
              </Alert>
            </div>
          )}
          {citations.length === 0 ? (
            <p className="muted" style={{ fontSize: 14 }}>No passages were retrieved for this assessment.</p>
          ) : (
            <div className="citations-grid">
              {citations.map((c, i) => (
                <figure key={i} className="citation">
                  <figcaption className="citation-head">
                    <BookOpen size={15} aria-hidden="true" />
                    <span>{c.document_title}</span>
                    <span className="page">
                      {c.page_number !== null && c.page_number !== undefined ? `p. ${c.page_number}` : 'Page unknown'}
                    </span>
                  </figcaption>
                  <blockquote>{c.snippet}</blockquote>
                  <div className="citation-foot">Relevance {c.similarity_score}</div>
                </figure>
              ))}
            </div>
          )}
        </section>
      )}

      {provenance && (
        <section className="detail-section">
          <details className="disclosure">
            <summary>
              <ChevronRight size={15} aria-hidden="true" />
              How this was graded: models, timings and the answer's fingerprint
            </summary>
            <div className="disclosure-body">
              <dl className="meta-grid">
                <div><dt>SHA-256 of the answer</dt><dd>{provenance.text_sha256 ? `${provenance.text_sha256.substring(0, 16)}…` : '–'}</dd></div>
                <div><dt>Feedback mode</dt><dd>{provenance.feedback_mode || '–'}</dd></div>
                <div><dt>Ollama calls</dt><dd>{provenance.ollama_calls ?? 0}</dd></div>
                <div><dt>Embedding model</dt><dd>{provenance.embedding_model || '–'}</dd></div>
                <div><dt>Reranker</dt><dd>{provenance.reranker_model || '–'}</dd></div>
                <div><dt>NLI classifier</dt><dd>{provenance.nli_model || '–'}</dd></div>
                {provenance.stage_durations && (
                  <>
                    <div><dt>Scoring</dt><dd>{provenance.stage_durations.numerical_scoring_ms} ms</dd></div>
                    <div><dt>Feedback</dt><dd>{provenance.stage_durations.feedback_generation_ms} ms</dd></div>
                    <div><dt>Total</dt><dd>{provenance.stage_durations.total_grading_ms} ms</dd></div>
                  </>
                )}
              </dl>
            </div>
          </details>
        </section>
      )}
    </>
  );
}
