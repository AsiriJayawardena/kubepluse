import type { Remediation, ValidationReport, ValidationStep } from '../../api/types';
import type { StateKind } from '../../components/status/StateLabel';

export const STEP_LABEL: Readonly<Record<ValidationStep['name'], string>> = {
  schema: 'Schema',
  evidence: 'Evidence',
  effect: 'Effect check',
  kubeconform: 'Kubeconform',
  dry_run: 'Server dry run',
  policy: 'Policy',
  sandbox: 'Sandbox',
};

/**
 * What every validation report has: a suggestion's ValidationReport, or an incident action's
 * ActionValidation (the same report without `suggestion_id`; data-formats §9).
 */
export type ValidationResult = Pick<ValidationReport, 'valid' | 'unsafe' | 'steps'>;

/** A step inside a sentence that says "check" itself: "the effect check failed", never "the effect check check". */
function stepName(name: ValidationStep['name']): string {
  return STEP_LABEL[name].replace(/ check$/, '').toLowerCase();
}

export interface ValidationSummary {
  state: StateKind;
  text: string;
}

/**
 * What a validation report supports, in words. A checkmark is a claim (docs/specs/ui-design.md,
 * "Status and severity"): it needs every check to have run and passed. Core runs the schema,
 * evidence and effect steps and skips the others, each with its reason, so a valid suggestion
 * usually reads "3 passed, 4 not run"; the steps under it say which. An effect check that cannot
 * tell counts as not run. Reports stored before that step existed have six steps.
 */
export function summarizeValidation(report: ValidationResult): ValidationSummary {
  const failed = report.steps.find((s) => s.status === 'fail');
  if (failed) return { state: 'failed', text: `Not valid: the ${stepName(failed.name)} check failed` };
  // Not valid, and nothing failed: the answer held no patch, so there was nothing to check.
  if (!report.valid) return { state: 'unknown', text: 'No patch to check' };
  const passed = report.steps.filter((s) => s.status === 'pass').length;
  const notRun = report.steps.length - passed;
  if (passed === 0) return { state: 'unknown', text: 'No check ran' };
  if (notRun > 0) return { state: 'partial', text: `${passed} passed, ${notRun} not run` };
  return { state: 'ok', text: passed === 1 ? 'The one check passed' : `All ${passed} checks passed` };
}

/**
 * A remediation job as one status label. "Completed" would say nothing about the result, so a
 * finished job is named by what came out of it: ready to review, partly checked, flagged unsafe,
 * rejected, or no patch at all.
 */
export function remediationJobView(
  job: Pick<Remediation, 'state' | 'suggestion' | 'validation'>,
): { state: StateKind; label: string } {
  if (job.state === 'queued') return { state: 'progress', label: 'Queued' };
  if (job.state === 'running') return { state: 'progress', label: 'Running' };
  if (job.state === 'failed') return { state: 'failed', label: 'Failed' };

  const failed = job.validation?.steps.find((s) => s.status === 'fail');
  if (failed) return { state: 'failed', label: `Failed: rejected by the ${stepName(failed.name)} check` };
  if (!job.suggestion) return { state: 'failed', label: 'Failed: no usable answer' };
  if (job.suggestion.status === 'insufficient_context') return { state: 'unknown', label: 'No patch: not enough evidence' };
  if (!job.validation) return { state: 'unknown', label: 'Not checked' };
  const summary = summarizeValidation(job.validation);
  // Such a patch passes its checks and still does something nobody should approve in passing.
  if (job.validation.valid && job.validation.unsafe.some((flag) => !flag.borderline)) return { state: 'investigate', label: 'Ready to review, flagged unsafe' };
  if (summary.state === 'ok') return { state: 'ok', label: 'Ready to review' };
  if (summary.state === 'partial') return { state: 'partial', label: 'Ready to review, partly checked' };
  return { state: 'unknown', label: summary.text };
}
