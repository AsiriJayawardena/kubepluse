import type { UnsafeFlag, ValidationStep } from '../../api/types';
import { STEP_LABEL, summarizeValidation, type ValidationResult } from './validationSummary';
import { KpTable } from '../../components/data/KpTable';
import { Notice } from '../../components/feedback';
import { StateLabel, type StateKind } from '../../components/status/StateLabel';

const STEP_STATE: Readonly<Record<ValidationStep['status'], { state: StateKind; label: string }>> = {
  pass: { state: 'ok', label: 'Passed' },
  fail: { state: 'failed', label: 'Failed' },
  skipped: { state: 'unknown', label: 'Not run' },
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

/**
 * The validation report: a one-line summary, the unsafe flags, then every step with its detail.
 * `stepNote` adds a sentence under a step's detail (an incident action's sandbox step says why it
 * never runs).
 */
export function ValidationReportView({
  report,
  hideUnsafe = false,
  label = 'Validation steps',
  stepNote,
  cardsBelowMd = false,
}: {
  report: ValidationResult;
  hideUnsafe?: boolean;
  /** The steps table's accessible name. */
  label?: string;
  stepNote?: (step: ValidationStep) => string | null;
  /** Stack the steps as cards below `md` (KpTable). */
  cardsBelowMd?: boolean;
}) {
  const summary = summarizeValidation(report);
  return (
    <div className="kp-validation">
      <p className="kp-validation__summary">
        <StateLabel state={summary.state} label={summary.text} />
      </p>
      {hideUnsafe ? null : <UnsafeFlags flags={report.unsafe} />}
      <KpTable<ValidationStep>
        label={label}
        rows={report.steps}
        rowKey={(s) => s.name}
        size="sm"
        cardsBelowMd={cardsBelowMd}
        columns={[
          { key: 'name', header: 'Check', render: (s) => STEP_LABEL[s.name] },
          {
            key: 'status',
            header: 'Result',
            render: (s) => <StateLabel {...STEP_STATE[s.status]} />,
          },
          {
            key: 'detail',
            header: 'Detail, or why it did not run',
            render: (s) => {
              const note = stepNote?.(s) ?? null;
              const detail = s.detail || <span className="kp-muted">No detail</span>;
              return note ? (
                <span className="kp-cell-stack">
                  <span>{detail}</span>
                  <span className="kp-muted">{note}</span>
                </span>
              ) : (
                detail
              );
            },
          },
        ]}
        empty={<span className="kp-muted">No steps were recorded.</span>}
      />
    </div>
  );
}
