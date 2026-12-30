/**
 * How a fix reads on the page (docs/specs/ui-design.md, "Fixes"; states and fields in data-formats §11).
 * Pure functions over core's document.
 */
import type { Fix, FixCandidate, FixSignal, FixState, FixSummary } from '../../api/types';
import type { StateKind } from '../../components/status/StateLabel';
import { formatDuration } from '../../lib/format';
import { objectRefLabel } from '../../lib/objects';

export interface StateView {
  state: StateKind;
  label: string;
}

/** The candidate a fix is about now: the approved one, else the preselected one, else the only one. */
export function mainCandidate(fix: FixSummary): FixCandidate | null {
  const id = fix.approval?.candidate_id ?? fix.choice?.candidate_id ?? null;
  return fix.candidates.find((c) => c.id === id) ?? (fix.candidates.length === 1 ? fix.candidates[0]! : null);
}

export function fixTitle(fix: FixSummary): string {
  const main = mainCandidate(fix);
  if (main) return main.title;
  if (fix.state === 'no_action') return 'No fix to offer';
  return fix.candidates.length > 0 ? `${fix.candidates.length} possible fixes` : `Fix for ${fix.trigger.type} ${fix.trigger.id}`;
}

/** `Deployment shop/web`, once it is clear which object this is about. */
export function fixObject(fix: FixSummary): string | null {
  const labels = new Set((fix.approval ? [mainCandidate(fix)] : fix.candidates).flatMap((c) => (c ? [objectRefLabel(c.target)] : [])));
  return labels.size === 1 ? [...labels][0]! : null;
}

/** Every signal was measured and met. A person who kept a change is the other way to a checkmark. */
export function allMet(signals: readonly FixSignal[]): boolean {
  return signals.length > 0 && signals.every((s) => s.result === 'met');
}

export function wasKept(fix: FixSummary): boolean {
  return fix.state === 'fixed' && (fix.verification?.detail.startsWith('Kept by ') ?? false);
}

/** Nobody has confirmed to have seen that this undo failed. */
export function needsLook(fix: FixSummary): boolean {
  return fix.state === 'undo_failed' && !fix.undo?.acknowledged;
}

/** Fixes that wait for a person. */
export function waitsForPerson(fix: FixSummary): boolean {
  return fix.state === 'awaiting_approval' || fix.state === 'partly_works' || needsLook(fix);
}

export function stateView(fix: FixSummary): StateView {
  switch (fix.state) {
    case 'planning':
      return { state: 'progress', label: 'Looking for a fix' };
    case 'choosing':
      return { state: 'progress', label: 'The model is choosing' };
    case 'checking':
      return { state: 'progress', label: 'Checking the changes' };
    case 'awaiting_approval':
      return { state: 'waiting', label: 'Waiting for your approval' };
    case 'applying':
      return { state: 'progress', label: 'Making the change' };
    case 'verifying':
      return { state: 'progress', label: 'Watching whether it works' };
    case 'partly_works':
      return { state: 'partial', label: 'Partly works' };
    case 'undoing':
      return { state: 'progress', label: 'Putting the old values back' };
    case 'undo_failed':
      return { state: 'failed', label: 'Undo failed' };
    case 'fixed':
      if (wasKept(fix)) return { state: 'ok', label: 'Kept by a person' };
      return { state: allMet(fix.verification?.signals ?? []) ? 'ok' : 'partial', label: 'Worked' };
    case 'undone':
      return { state: 'undone', label: 'Undone' };
    case 'superseded':
      return { state: 'unknown', label: 'Changed by someone else' };
    case 'no_action':
      return { state: 'unknown', label: 'No fix to offer' };
    case 'refused':
      return { state: 'unknown', label: 'Not made' };
    case 'rejected':
      return { state: 'unknown', label: 'Declined' };
    case 'expired':
      return { state: 'unknown', label: 'Expired' };
    case 'failed':
      return { state: 'failed', label: 'Planning failed' };
  }
}

/** A signal that is not met is on its way while the change is watched, and a failure afterwards. */
export function signalView(signal: FixSignal, watching: boolean): StateView {
  if (signal.result === 'met') return { state: 'ok', label: 'Met' };
  if (signal.result === 'missing') return { state: 'unknown', label: 'Cannot tell' };
  return watching ? { state: 'progress', label: 'Not yet' } : { state: 'failed', label: 'Not met' };
}

// ------------------------------------------------------------------ the five stages

export interface Stage {
  name: string;
  state: StateKind;
  text: string;
}

const STAGES: readonly { name: string; of: readonly FixState[] }[] = [
  { name: 'Evidence', of: ['planning'] },
  { name: 'Model', of: ['choosing'] },
  { name: 'Checks', of: ['checking'] },
  { name: 'Approval', of: ['awaiting_approval'] },
  { name: 'Watching', of: ['applying', 'verifying', 'partly_works', 'undoing'] },
];

/** Seconds a fix has spent in these states, up to `now` when it is in one of them. */
function secondsIn(fix: Fix, states: readonly FixState[], now: number): number {
  return fix.timeline.reduce((sum, step, i) => {
    if (!states.includes(step.state)) return sum;
    const next = fix.timeline[i + 1];
    return sum + Math.max(0, (next ? Date.parse(next.at) : now) - Date.parse(step.at)) / 1_000;
  }, 0);
}

function stageEnd(fix: Fix, name: string): { state: StateKind; text: string } {
  switch (name) {
    case 'Model':
      if (fix.choice?.by === 'rules') return { state: 'unknown', text: fix.choice.error?.startsWith('off') ? 'Not asked' : 'No answer' };
      return { state: 'ok', text: 'Answered' };
    case 'Checks': {
      const passed = fix.candidates.filter((c) => c.dry_run.result === 'pass').length;
      const ran = fix.candidates.filter((c) => c.dry_run.result !== 'not_run').length;
      if (ran === 0) return { state: 'unknown', text: 'Not run' };
      return passed === fix.candidates.length ? { state: 'ok', text: 'Passed' } : { state: 'partial', text: `${passed} of ${fix.candidates.length} passed` };
    }
    case 'Approval':
      return fix.approval ? { state: 'ok', text: 'Approved' } : { state: 'unknown', text: stateView(fix).label };
    case 'Watching': {
      const end = stateView(fix);
      return { state: end.state, text: end.label };
    }
    default:
      return { state: 'ok', text: 'Collected' };
  }
}

/** Evidence, Model, Checks, Approval and Watching: what each came to, and how long it took. */
export function stages(fix: Fix, now: number): Stage[] {
  const reached = new Set(fix.timeline.map((step) => step.state));
  return STAGES.map(({ name, of }) => {
    if (!of.some((state) => reached.has(state))) return { name, state: 'unknown', text: 'Not reached' };
    const seconds = secondsIn(fix, of, now);
    const took = seconds >= 1 ? `, ${formatDuration(seconds)}` : '';
    if (of.includes(fix.state)) return { name, state: stateView(fix).state, text: `${stateView(fix).label}${took}` };
    const end = stageEnd(fix, name);
    return { name, state: end.state, text: `${end.text}${took}` };
  });
}

/** When the fix came into its state. */
export function since(fix: Fix): string {
  return fix.timeline.at(-1)?.at ?? fix.created_at;
}

/** `usually about 3 min`, from the median of the last picks. */
export function usualTime(seconds: number | null | undefined): string | null {
  if (!seconds) return null;
  return seconds < 60 ? 'usually under a minute' : `usually about ${Math.round(seconds / 60)} min`;
}

/** Core's short details begin with a small letter, because they also stand inside sentences. */
export function sentence(text: string): string {
  return text ? `${text.charAt(0).toUpperCase()}${text.slice(1)}${/[.!?]$/.test(text) ? '' : '.'}` : '';
}

export function show(value: unknown): string {
  return typeof value === 'string' ? value : JSON.stringify(value);
}

/** The exact change, as it can be copied: the JSON Patch, or the version it goes back to. */
export function patchText(candidate: FixCandidate): string {
  return JSON.stringify(candidate.operations ?? candidate.previous_revision, null, 2);
}

const UNDO_REASON = {
  does_not_work: 'The change did not work.',
  cannot_tell: 'KubePulse could not tell whether the change worked, so it did not keep it.',
  no_verdict: 'Nobody judged the change in time. The fixer then puts the old values back on its own.',
  requested: 'A person asked for it.',
} as const;

export function undoReason(fix: FixSummary): string {
  const reason = fix.undo?.reason ?? (fix.undo?.requested_by ? 'requested' : null);
  return reason ? UNDO_REASON[reason] : '';
}
