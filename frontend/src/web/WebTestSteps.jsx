import React from 'react';
import { describeStep, parseSpec } from './describe';

// A web test as numbered steps (and its script, if it has one)
export default function WebTestSteps({ text }) {
  const spec = parseSpec(text);
  if (!spec) return <pre className="io-pre">{text}</pre>;
  return (
    <div className="web-steps">
      {spec.description && <p>{spec.description}</p>}
      {spec.steps?.length > 0 && <ol>{spec.steps.map((s, i) => <li key={i}>{describeStep(s)}</li>)}</ol>}
      {spec.script && (
        <>
          <p className="muted small">Then these checks run in the page:</p>
          <pre className="io-pre">{spec.script.trim()}</pre>
        </>
      )}
      {spec.viewport && <p className="muted small">In a window {spec.viewport.width} × {spec.viewport.height} pixels.</p>}
    </div>
  );
}
