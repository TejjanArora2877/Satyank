import React from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import 'katex/dist/katex.min.css';

// A problem statement: Markdown with tables and $math$ (KaTeX, bundled, no network).
// Raw HTML in the Markdown is shown as text, never run.
export default function Statement({ text, empty = 'No statement yet.' }) {
  if (!text?.trim()) return <p className="muted">{empty}</p>;
  return (
    <div className="statement prose">
      <ReactMarkdown remarkPlugins={[remarkGfm, remarkMath]} rehypePlugins={[[rehypeKatex, { throwOnError: false }]]}>
        {text}
      </ReactMarkdown>
    </div>
  );
}
