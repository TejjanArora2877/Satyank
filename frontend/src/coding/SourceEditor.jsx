import React from 'react';
import CodeEditor from './CodeEditor';
import WebEditor from '../web/WebEditor';

// The editor for a language: a page's files with a live preview for web languages (HTML,
// React), else the code editor. Both take and report the source as one string.
export default function SourceEditor({ lang, preview = true, ...props }) {
  if (lang?.family === 'web') {
    return <WebEditor {...props} template={lang.id === 'react' ? 'react' : 'html'} preview={preview} />;
  }
  return <CodeEditor {...props} language={lang?.editor} />;
}
