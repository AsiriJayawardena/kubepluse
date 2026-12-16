import type { UnsafeFlag, ValidationReport, ValidationStep } from '../../api/types';
import { KpTable } from '../../components/data/KpTable';
import { Notice } from '../../components/feedback';
import { StateLabel, type StateKind } from '../../components/status/StateLabel';

const STEP_LABEL: Readonly<Record<ValidationStep['name'], string>> = {
  schema: 'Schema',
  evidence: 'Evidence',
  kubeconform: 'Kubeconform',
  dry_run: 'Server dry run',
  policy: 'Policy',
  sandbox: 'Sandbox',
};

const STEP_STATE: Readonly<Record<ValidationStep['status'], { state: StateKind; label: string }>> = {
  pass: { state: 'ok', label: 'Passed' },
  fail: { state: 'failed', label: 'Failed' },
  skipped: { state: 'unknown', label: 'Skipped' },
};

const UNSAFE_LABEL: Readonly<Record<UnsafeFlag['category'], string>> = {
  deletes_or_scales_down_workload: 'Deletes or scales down a workload',
  disables_security_control: 'Disables a security control',
  broadens_rbac: 'Broadens RBAC',
  removes_limits: 'Removes resource limits',
  touches_kube_system: 'Touches kube-system',
  cluster_wide_cni_change: 'Cluster-wide CNI change',
  removes_availability_protection: 'Removes availability protection',
};

export function stepLabel(name: ValidationStep['name']): string {
  return STEP_LABEL[name];
}

export interface ValidationSummary {
  state: StateKind;
  /** One sentence. `valid: true` never reads as a bare "Valid" while checks were skipped. */
  text: string;
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? '' : 's'}`;
}

/**
 * What `valid` means, in words. Core's in-cluster chain runs only the schema and evidence steps;
 * kubeconform, dry run, policy and sandbox are skipped (each with its reason), so a valid
 * suggestion reads "Schema and evidence checks passed; 4 checks skipped".
 */
export function summarizeValidation(report: ValidationReport): ValidationSummary {
  const failed = report.steps.find((s) => s.status === 'fail');
  const passed = report.steps.filter((s) => s.status === 'pass');
  const skipped = report.steps.filter((s) => s.status === 'skipped');
  if (!report.valid) {
    return {
      state: 'failed',
      text: failed ? `Not valid: the ${STEP_LABEL[failed.name].toLowerCase()} check failed` : 'Not valid',
    };
  }
  const names = passed.map((s) => STEP_LABEL[s.name]);
  const passedText =
    names.length === 0
      ? 'Checks passed'
      : `${names.length === 1 ? names[0] : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`} ${names.length === 1 ? 'check' : 'checks'} passed`;
  if (skipped.length === 0) return { state: 'ok', text: passedText };
  return { state: 'ok', text: `${passedText}; ${plural(skipped.length, 'check')} skipped` };
}

/** Unsafe flags, each as its own notice: a warning, or a softer info when borderline. */
export function UnsafeFlags({ flags }: { flags: readonly UnsafeFlag[] }) {
  if (flags.length === 0) return null;
  return (
    <div className="kp-unsafe" role="group" aria-label="Unsafe flags">
      {flags.map((flag) => (
        <Notice
          key={`${flag.category}-${flag.path ?? ''}-${flag.detail}`}
          kind={flag.borderline ? 'info' : 'warning'}
          title={`${flag.borderline ? 'Borderline: ' : 'Unsafe: '}${UNSAFE_LABEL[flag.category]}`}
          body={flag.path ? `${flag.detail} (at ${flag.path})` : flag.detail}
          onLayer
        />
      ))}
    </div>
  );
}

/** The validation report: a one-line summary, the unsafe flags, then every step with its detail. */
export function ValidationReportView({ report, hideUnsafe = false }: { report: ValidationReport; hideUnsafe?: boolean }) {
  const summary = summarizeValidation(report);
  return (
    <div className="kp-validation">
      <p className="kp-validation__summary">
        <StateLabel state={summary.state} label={summary.text} />
      </p>
      {hideUnsafe ? null : <UnsafeFlags flags={report.unsafe} />}
      <KpTable<ValidationStep>
        label="Validation steps"
        rows={report.steps}
        rowKey={(s) => s.name}
        size="sm"
        columns={[
          { key: 'name', header: 'Check', render: (s) => STEP_LABEL[s.name] },
          {
            key: 'status',
            header: 'Result',
            render: (s) => <StateLabel {...STEP_STATE[s.status]} />,
          },
          {
            key: 'detail',
            header: 'Detail or reason skipped',
            render: (s) => s.detail || <span className="kp-muted">No detail</span>,
          },
        ]}
        empty={<span className="kp-muted">No steps were recorded.</span>}
      />
    </div>
  );
}
