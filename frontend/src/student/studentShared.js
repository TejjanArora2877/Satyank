import { formatDateTime } from '../components/ui';

export const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
export const fmtPoints = (n) => (n == null ? '' : Number(Number(n).toFixed(2)).toString());

// "Due Mon 5 Jan, 23:59 · late work until …, −10% a day (at most 50%)"
export function deadlineText(a) {
  if (a.mode === 'timed') {
    const timed = [`Timed test, ${a.duration_minutes} minutes`];
    if (a.window === 'upcoming' && a.opens_at) timed.push(`starts from ${formatDateTime(a.opens_at)}`);
    if (a.closes_at) timed.push(`finish by ${formatDateTime(a.closes_at)}`);
    return timed.join(' · ');
  }
  const parts = [];
  if (a.window === 'upcoming' && a.opens_at) parts.push(`Opens ${formatDateTime(a.opens_at)}`);
  if (a.due_at) parts.push(`Due ${formatDateTime(a.due_at)}`);
  if (a.closes_at && a.due_at && a.closes_at > a.due_at) {
    let late = `late work until ${formatDateTime(a.closes_at)}`;
    if (a.late_penalty_pct > 0) {
      late += `, −${fmtPoints(a.late_penalty_pct)}% a day`;
      if (a.late_penalty_cap_pct < 100) late += ` (at most ${fmtPoints(a.late_penalty_cap_pct)}%)`;
    }
    parts.push(late);
  } else if (a.closes_at && !a.due_at) {
    parts.push(`Closes ${formatDateTime(a.closes_at)}`);
  }
  return parts.join(' · ') || 'No due date';
}

// When the work is due (or, past that, when it closes), in ms; null without a deadline
export function deadlineOf(a) {
  const due = a.due_at && a.mode !== 'timed' ? Date.parse(a.due_at) : null;
  if (due && (due > Date.now() || !a.closes_at)) return due;
  return a.closes_at ? Date.parse(a.closes_at) : due;
}

// Open work the student still has something to hand in for
export function isToDo(a) {
  if (a.status !== 'published' || a.window !== 'open') return false;
  if (a.mode === 'timed') return !a.attempt || a.attempt.active;
  return a.kind === 'coding' && a.parts ? a.handed_in < a.parts : !a.handed_in;
}

export function stateOf(a) {
  if (a.status === 'archived') return { label: 'Closed', tone: 'badge-neutral' };
  if (a.window === 'upcoming') return { label: 'Coming up', tone: 'badge-neutral' };
  if (a.window === 'closed') return { label: 'Closed', tone: 'badge-neutral' };
  if (a.mode === 'timed') {
    if (a.attempt?.active) return { label: 'In progress', tone: 'badge-warning' };
    if (a.attempt) return { label: 'Finished', tone: 'badge-neutral' };
    return { label: 'Ready to start', tone: 'badge-success' };
  }
  if (a.due_at && new Date(a.due_at) < new Date()) return { label: 'Late', tone: 'badge-warning' };
  return { label: 'Open', tone: 'badge-success' };
}
