export const KIND_LABELS = {
  stdio: 'Input and output',
  function: 'Function',
  sql: 'SQL query',
  web: 'Web page',
};

export const CHECKERS = [
  { id: 'tokens', label: 'Same words and numbers (ignores spacing)', kinds: ['stdio'] },
  { id: 'lines', label: 'Same lines (ignores trailing spaces)', kinds: ['stdio'] },
  { id: 'exact', label: 'Exactly the same bytes', kinds: ['stdio'] },
  { id: 'tokens_ci', label: 'Same words, any letter case', kinds: ['stdio'] },
  { id: 'float', label: 'Numbers within a tolerance', kinds: ['stdio'] },
  { id: 'unordered_lines', label: 'Same lines in any order', kinds: ['stdio'] },
  { id: 'unordered_tokens', label: 'Same words in any order', kinds: ['stdio'] },
  { id: 'json_struct', label: 'Same value', kinds: ['function'] },
  { id: 'sql_resultset', label: 'Same rows', kinds: ['sql'] },
  { id: 'custom', label: 'My own checker program', kinds: ['stdio', 'function'] },
];

export const EXPECTED = [
  { id: 'AC', label: 'Accepted' },
  { id: 'WA', label: 'Wrong answer' },
  { id: 'TLE', label: 'Time limit exceeded' },
  { id: 'MLE', label: 'Memory limit exceeded' },
  { id: 'RE', label: 'Runtime error' },
  { id: 'CE', label: 'Compilation error' },
  { id: 'FAIL', label: 'Anything but accepted' },
];

export const TYPES = ['int', 'long', 'double', 'bool', 'char', 'string',
  'int[]', 'long[]', 'double[]', 'bool[]', 'char[]', 'string[]',
  'int[][]', 'long[][]', 'double[][]', 'bool[][]', 'char[][]', 'string[][]',
  'ListNode', 'TreeNode'];

export function testCount(problem) {
  return (problem?.groups || []).reduce((n, g) => n + g.tests.length, 0);
}

// Mutations answer with the whole problem; anything else means reloading it
export async function problemAfter(promise, id, api) {
  const res = await promise;
  return res && res.groups ? res : api.problem(id);
}
