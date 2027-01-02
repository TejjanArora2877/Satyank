// A web test's steps in words, for students (samples) and teachers (test previews)
const q = (v) => `“${v}”`;
const compare = (s) => ('equals' in s ? `is ${q(s.equals)}` : 'contains' in s ? `contains ${q(s.contains)}`
  : 'matches' in s ? `matches the pattern ${q(s.matches)}` : '');

export function describeStep(s) {
  if (s.label) return s.label;
  if ('do' in s) {
    switch (s.do) {
      case 'click': return `Click ${q(s.selector)}`;
      case 'fill': return `Type ${q(s.text)} into ${q(s.selector)}`;
      case 'press': return s.selector ? `Press ${s.key} in ${q(s.selector)}` : `Press ${s.key}`;
      case 'select': return `Choose ${q(s.value)} in ${q(s.selector)}`;
      case 'check': return `Tick ${q(s.selector)}`;
      case 'uncheck': return `Untick ${q(s.selector)}`;
      case 'hover': return `Point at ${q(s.selector)}`;
      case 'wait': return `Wait ${s.ms} ms`;
      default: return `${s.do} ${q(s.selector || '')}`;
    }
  }
  const what = q(s.selector);
  switch (s.expect) {
    case 'exists': return `Check that ${what} is on the page`;
    case 'missing': return `Check that ${what} isn’t on the page`;
    case 'visible': return `Check that ${what} can be seen`;
    case 'hidden': return `Check that ${what} is hidden`;
    case 'count': return `Check that there ${'equals' in s ? `are ${s.equals}` : [('min' in s ? `at least ${s.min}` : ''), ('max' in s ? `at most ${s.max}` : '')].filter(Boolean).join(' and ')} ${what}`;
    case 'text': return `Check that the text of ${what} ${compare(s)}`;
    case 'value': return `Check that the value of ${what} ${compare(s)}`;
    case 'attribute': return `Check that ${what} has ${s.name}${compare(s) ? ` that ${compare(s)}` : ''}`;
    case 'style': return `Check that ${what} has ${s.property}: ${s.equals}`;
    case 'class': return `Check that ${what} has the class ${q(s.name)}`;
    case 'no_errors': return 'Check that the page has no errors';
    case 'console': return `Check that the console shows something that ${compare(s)}`;
    default: return JSON.stringify(s);
  }
}

export function parseSpec(text) {
  try {
    const spec = JSON.parse(text || '');
    return spec && typeof spec === 'object' ? spec : null;
  } catch {
    return null;
  }
}
