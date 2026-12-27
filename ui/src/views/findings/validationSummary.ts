import type { ValidationReport, ValidationStep } from '../../api/types';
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
  return STEP_LABEL[name].replace(/ check$/, '');
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? '' : 's'}`;
}

export interface ValidationSummary {
  state: StateKind;
  /** One sentence. `valid: true` never reads as a bare "Valid" while checks were skipped. */
  text: string;
}

/**
 * What `valid` means, in words. Core's in-cluster chain runs the schema, evidence and effect steps;
 * kubeconform, dry run, policy and sandbox are skipped (each with its reason), so a valid suggestion
 * reads "Schema, evidence and effect checks passed; 4 checks skipped". An effect check that cannot
 * tell is skipped too. Reports stored before that step existed have six steps.
 */
export function summarizeValidation(report: ValidationResult): ValidationSummary {
  const failed = report.steps.find((s) => s.status === 'fail');
  const passed = report.steps.filter((s) => s.status === 'pass');
  const skipped = report.steps.filter((s) => s.status === 'skipped');
  if (!report.valid) {
    return {
      state: 'failed',
      text: failed ? `Not valid: the ${stepName(failed.name).toLowerCase()} check failed` : 'Not valid',
    };
  }
  // Sentence case: "Schema, evidence and effect checks passed".
  const names = passed.map((s, i) => (i === 0 ? stepName(s.name) : stepName(s.name).toLowerCase()));
  const passedText =
    names.length === 0
      ? 'Checks passed'
      : `${names.length === 1 ? names[0] : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`} ${names.length === 1 ? 'check' : 'checks'} passed`;
  if (skipped.length === 0) return { state: 'ok', text: passedText };
  return { state: 'ok', text: `${passedText}; ${plural(skipped.length, 'check')} skipped` };
}

