/**
 * Words and small derivations for incident analyses ("Explain with AI"; docs/specs/api.md "Incident
 * analyses", data-formats §9 "IncidentAnalysis"). Pure functions over the generated API types.
 */
import type {
  AnalysisActionKind,
  AnalysisJob,
  IncidentPackItemRef,
  ValidationStep,
} from '../../api/types';
import type { StateKind } from '../../components/status/StateLabel';

/**
 * The model name the testbed's stand-in provider reports (testbed/llm-stub). Its answers come from
 * fixed rules, not from a model, and the dashboard says so wherever it shows one.
 */
export const STAND_IN_MODEL = 'kubepulse-llm-stub-not-a-model';

/** True when the job asked the stand-in, or its answer names it. */
export function isStandIn(job: Pick<AnalysisJob, 'model' | 'analysis'>): boolean {
  return job.model === STAND_IN_MODEL || job.analysis?.model === STAND_IN_MODEL;
}

/** An element id for one analysis on the incident page. */
export function analysisAnchor(id: string): string {
  return `analysis-${id}`;
}

export interface JobView {
  state: StateKind;
  label: string;
}

/** The job's state and outcome as one status label. */
export function analysisJobView(job: Pick<AnalysisJob, 'state' | 'outcome'>): JobView {
  switch (job.state) {
    case 'queued':
      return { state: 'progress', label: 'Queued' };
    case 'running':
      return { state: 'progress', label: 'Running' };
    case 'failed':
      return { state: 'failed', label: 'Failed' };
    case 'completed':
      switch (job.outcome) {
        case 'ok':
          return { state: 'ok', label: 'Explained' };
        case 'insufficient_context':
          return { state: 'unknown', label: 'Not enough evidence' };
        case 'rejected':
          return { state: 'failed', label: 'Rejected: the answer failed the checks' };
        default:
          return { state: 'unknown', label: 'Completed' };
      }
  }
}

export const ACTION_KIND_LABEL: Readonly<Record<AnalysisActionKind, string>> = {
  rollback: 'Rollback',
  patch: 'Patch',
  scale: 'Scale',
  manual: 'Manual step',
};

export const PACK_KIND_LABEL: Readonly<Record<IncidentPackItemRef['kind'], string>> = {
  incident: 'Incident',
  event: 'Kubernetes event',
  status: 'Status',
  change: 'Change record',
  'log-template': 'Log template',
  detection: 'Detection',
  yaml: 'Object',
  'configmap-keys': 'ConfigMap keys',
  'node-labels': 'Node labels and taints',
  kb: 'KB entry',
};

/** The change record a `change` pack item stands for (`source: "change c_…"`), else null. */
export function changeIdOfItem(item: { kind: string; source: string }): string | null {
  if (item.kind !== 'change') return null;
  const match = /^change (c_[0-9a-f]+)$/.exec(item.source.trim());
  return match?.[1] ?? null;
}

/**
 * Why the sandbox step never runs for an incident action (data-formats §9, "Validation"). Shown
 * under the step, whatever core's detail says.
 */
export const SANDBOX_NOTE =
  'Always skipped for incident actions: KubePulse has no scenario harness that can replay an arbitrary incident, so no patch is tried in a sandbox.';

export function sandboxNote(step: ValidationStep): string | null {
  return step.name === 'sandbox' && step.status === 'skipped' ? SANDBOX_NOTE : null;
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string' && v.trim() !== '') : [];
}

export interface PackGaps {
  /** Linked changes, objects and KB entries the inputs did not hold (`metadata.missing`). */
  missing: string[];
  /** Items left out because they did not fit the token budget (`metadata.dropped`). */
  dropped: string[];
  /** Why there are no log templates (`metadata.log_templates.note`), else null. */
  logTemplates: string | null;
}

/** What the evidence pack lacked, read defensively from `pack.metadata` (untyped in the API). */
export function packGaps(metadata: Readonly<Record<string, unknown>> | null | undefined): PackGaps {
  const meta = metadata ?? {};
  const logs = meta.log_templates;
  const note = typeof logs === 'object' && logs !== null ? (logs as Record<string, unknown>).note : null;
  return {
    missing: strings(meta.missing),
    dropped: strings(meta.dropped),
    logTemplates: typeof note === 'string' && note.trim() !== '' ? note : null,
  };
}

export function hasGaps(gaps: PackGaps): boolean {
  return gaps.missing.length > 0 || gaps.dropped.length > 0 || gaps.logTemplates !== null;
}

/** Who started the job: a person (`requested_by`), or core itself with `incidents.explain: auto`. */
export function analysisTriggerText(job: Pick<AnalysisJob, 'trigger' | 'requested_by'>): string {
  return job.trigger === 'auto'
    ? 'Automatic: started by core because incidents.explain is auto'
    : `Requested by ${job.requested_by || 'someone'}`;
}
