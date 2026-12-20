import type { WorkloadStatus } from '../../api/types';
import { StateLabel } from '../../components/status/StateLabel';
import { WORKLOAD_STATUS } from './workloadModel';

/** A workload's status as an icon shape and a word (never colour alone). */
export function WorkloadStatusLabel({ status }: { status: WorkloadStatus }) {
  return <StateLabel {...WORKLOAD_STATUS[status]} />;
}
