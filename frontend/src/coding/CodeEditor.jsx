import React, { useEffect, useRef } from 'react';
import { EditorState, Compartment } from '@codemirror/state';
import {
  EditorView, keymap, lineNumbers, highlightActiveLine, highlightActiveLineGutter, drawSelection,
  highlightSpecialChars, placeholder as placeholderExt,
} from '@codemirror/view';
import { defaultKeymap, history, historyKeymap, indentWithTab } from '@codemirror/commands';
import {
  bracketMatching, foldGutter, indentOnInput, indentUnit, syntaxHighlighting, HighlightStyle,
} from '@codemirror/language';
import { closeBrackets, closeBracketsKeymap } from '@codemirror/autocomplete';
import { highlightSelectionMatches, searchKeymap } from '@codemirror/search';
import { tags as t } from '@lezer/highlight';
import { python } from '@codemirror/lang-python';
import { cpp } from '@codemirror/lang-cpp';
import { java } from '@codemirror/lang-java';
import { javascript } from '@codemirror/lang-javascript';
import { sql } from '@codemirror/lang-sql';

// The profile's `editor` name -> CodeMirror language
const LANGUAGES = {
  python: () => python(),
  cpp: () => cpp(),
  java: () => java(),
  javascript: () => javascript(),
  typescript: () => javascript({ typescript: true }),
  sql: () => sql(),
};

// Colours come from the page's tokens, so the editor follows light and dark mode
const theme = EditorView.theme({
  '&': {
    backgroundColor: 'var(--surface)',
    color: 'var(--ink)',
    fontSize: '13.5px',
    border: '1px solid var(--line-strong)',
    borderRadius: 'var(--r-ctl)',
  },
  '&.cm-focused': { outline: 'none', borderColor: 'var(--accent)', boxShadow: '0 0 0 3px var(--accent-ring)' },
  '.cm-scroller': { fontFamily: 'var(--font-mono)', lineHeight: '1.55' },
  '.cm-content': { caretColor: 'var(--ink)', padding: '8px 0' },
  '.cm-gutters': {
    backgroundColor: 'var(--surface-2)', color: 'var(--ink-3)', border: 'none',
    borderRight: '1px solid var(--line)', borderRadius: 'var(--r-ctl) 0 0 var(--r-ctl)',
  },
  '.cm-activeLine': { backgroundColor: 'var(--hover)' },
  '.cm-activeLineGutter': { backgroundColor: 'var(--hover)', color: 'var(--ink-2)' },
  '.cm-selectionBackground, &.cm-focused .cm-selectionBackground, ::selection': { backgroundColor: 'var(--accent-ring) !important' },
  '.cm-cursor': { borderLeftColor: 'var(--ink)' },
  '.cm-matchingBracket': { backgroundColor: 'var(--accent-soft)', outline: '1px solid var(--accent-ring)' },
  '.cm-placeholder': { color: 'var(--ink-3)' },
  '.cm-foldGutter span': { color: 'var(--ink-3)' },
});

const highlight = HighlightStyle.define([
  { tag: [t.keyword, t.controlKeyword, t.moduleKeyword, t.operatorKeyword], color: 'var(--code-keyword)' },
  { tag: [t.string, t.special(t.string), t.regexp], color: 'var(--code-string)' },
  { tag: [t.number, t.bool, t.null, t.atom], color: 'var(--code-number)' },
  { tag: [t.comment, t.lineComment, t.blockComment], color: 'var(--code-comment)', fontStyle: 'italic' },
  { tag: [t.function(t.variableName), t.function(t.propertyName)], color: 'var(--code-function)' },
  { tag: [t.typeName, t.className, t.namespace], color: 'var(--code-type)' },
  { tag: [t.definition(t.variableName)], color: 'var(--ink)' },
  { tag: [t.processingInstruction, t.meta], color: 'var(--code-meta)' },
  { tag: t.invalid, color: 'var(--fail)' },
]);

/**
 * A code editor (CodeMirror 6). Ctrl/Cmd+Enter calls onRun, Ctrl/Cmd+Shift+Enter onSubmit.
 * `value` is read on mount and whenever `resetKey` changes (e.g. another file is opened);
 * typing reports through onChange without the parent having to feed the text back.
 */
export default function CodeEditor({
  value, onChange, language, readOnly = false, minHeight = 240, maxHeight, onRun, onSubmit, resetKey,
  placeholder, ariaLabel = 'Code editor',
}) {
  const host = useRef(null);
  const view = useRef(null);
  const lang = useRef(new Compartment());
  const ro = useRef(new Compartment());
  const handlers = useRef({ onChange, onRun, onSubmit });
  handlers.current = { onChange, onRun, onSubmit };

  useEffect(() => {
    const runKeys = keymap.of([
      { key: 'Mod-Enter', run: () => { handlers.current.onRun?.(); return Boolean(handlers.current.onRun); } },
      { key: 'Mod-Shift-Enter', run: () => { handlers.current.onSubmit?.(); return Boolean(handlers.current.onSubmit); } },
    ]);
    const state = EditorState.create({
      doc: value || '',
      extensions: [
        runKeys,
        lineNumbers(), highlightActiveLineGutter(), highlightSpecialChars(), history(), foldGutter(),
        drawSelection(), indentOnInput(), bracketMatching(), closeBrackets(), highlightActiveLine(),
        highlightSelectionMatches(), indentUnit.of('    '), EditorState.tabSize.of(4),
        keymap.of([...closeBracketsKeymap, ...defaultKeymap, ...searchKeymap, ...historyKeymap, indentWithTab]),
        syntaxHighlighting(highlight), theme,
        EditorView.contentAttributes.of({ 'aria-label': ariaLabel }),
        placeholder ? placeholderExt(placeholder) : [],
        lang.current.of(LANGUAGES[language]?.() || []),
        ro.current.of([EditorState.readOnly.of(readOnly), EditorView.editable.of(!readOnly)]),
        EditorView.updateListener.of((u) => {
          if (u.docChanged) handlers.current.onChange?.(u.state.doc.toString());
        }),
      ],
    });
    view.current = new EditorView({ state, parent: host.current });
    return () => view.current?.destroy();
    // Created once; language, read-only and the text are updated below
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    view.current?.dispatch({ effects: lang.current.reconfigure(LANGUAGES[language]?.() || []) });
  }, [language]);

  useEffect(() => {
    view.current?.dispatch({
      effects: ro.current.reconfigure([EditorState.readOnly.of(readOnly), EditorView.editable.of(!readOnly)]),
    });
  }, [readOnly]);

  useEffect(() => {
    const v = view.current;
    if (!v) return;
    const text = value || '';
    if (v.state.doc.toString() !== text) {
      v.dispatch({ changes: { from: 0, to: v.state.doc.length, insert: text } });
    }
    // Only when the parent opens other content, not on every keystroke
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resetKey]);

  return (
    <div
      className="code-editor"
      ref={host}
      style={{ '--editor-min-h': `${minHeight}px`, '--editor-max-h': maxHeight ? `${maxHeight}px` : 'none' }}
    />
  );
}
