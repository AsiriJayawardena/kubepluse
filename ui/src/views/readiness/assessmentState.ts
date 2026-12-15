import type { StateKind } from '../../components/status/StateLabel';

/** An UpgradeAssessment phase (Pending, Running, Completed, Failed) as a state label. */
export function assessmentState(phase: string): { state: StateKind; label: string } {
  switch (phase) {
    case 'Completed':
      return { state: 'ok', label: 'Completed' };
    case 'Failed':
      return { state: 'failed', label: 'Failed' };
    case 'Running':
      return { state: 'progress', label: 'Running' };
    case 'Pending':
      return { state: 'progress', label: 'Pending' };
    default:
      return { state: 'unknown', label: phase || 'Unknown' };
  }
}
