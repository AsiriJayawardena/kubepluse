import { Select, SelectItem } from '@carbon/react';
import { useMemo, useState } from 'react';

import type { Finding } from '../../api/types';
import { EmptyState } from '../../components/data/states';
import { SEVERITIES, SEVERITY_LABEL } from '../../components/status/severity';
import { FindingsTable } from '../findings/FindingsTable';
import { CLUSTER_SCOPED, DEFAULT_FILTERS, filterChoices, filterFindings, type FindingFilters } from './readinessModel';

/** Findings of one assessment with severity, namespace, kind and status filters. */
export function AssessmentFindings({ assessmentId, findings }: { assessmentId: string; findings: readonly Finding[] }) {
  const [filters, setFilters] = useState<FindingFilters>(DEFAULT_FILTERS);
  const choices = useMemo(() => filterChoices(findings), [findings]);
  const shown = useMemo(() => filterFindings(findings, filters), [findings, filters]);
  const set = <K extends keyof FindingFilters>(key: K, value: FindingFilters[K]) =>
    setFilters((current) => ({ ...current, [key]: value }));
  const narrowed = filters.minSeverity !== 'all' || filters.namespace !== 'all' || filters.kind !== 'all';

  const toolbar = (
    <>
      <Select
        id={`kp-filter-severity-${assessmentId}`}
        labelText="Severity"
        inline
        size="sm"
        value={filters.minSeverity}
        onChange={(e) => set('minSeverity', e.target.value as FindingFilters['minSeverity'])}
      >
        <SelectItem value="all" text="All" />
        {SEVERITIES.filter((s) => s !== 'info').map((s) => (
          <SelectItem key={s} value={s} text={s === 'critical' ? 'Critical' : `${SEVERITY_LABEL[s]} and above`} />
        ))}
      </Select>
      <Select
        id={`kp-filter-namespace-${assessmentId}`}
        labelText="Namespace"
        inline
        size="sm"
        value={filters.namespace}
        onChange={(e) => set('namespace', e.target.value)}
      >
        <SelectItem value="all" text="All" />
        {choices.namespaces.map((ns) => (
          <SelectItem key={ns || '(cluster)'} value={ns} text={ns === CLUSTER_SCOPED ? 'Cluster-scoped' : ns} />
        ))}
      </Select>
      <Select
        id={`kp-filter-kind-${assessmentId}`}
        labelText="Kind"
        inline
        size="sm"
        value={filters.kind}
        onChange={(e) => set('kind', e.target.value)}
      >
        <SelectItem value="all" text="All" />
        {choices.kinds.map((kind) => (
          <SelectItem key={kind} value={kind} text={kind} />
        ))}
      </Select>
      <Select
        id={`kp-filter-status-${assessmentId}`}
        labelText="Status"
        inline
        size="sm"
        value={filters.status}
        onChange={(e) => set('status', e.target.value as FindingFilters['status'])}
      >
        <SelectItem value="open" text="Open" />
        <SelectItem value="all" text="Open and resolved" />
      </Select>
    </>
  );

  return (
    <>
      <p className="kp-muted" aria-live="polite">
        Showing {shown.length} of {findings.length} findings.
      </p>
      <FindingsTable
        label={`Findings for assessment ${assessmentId}`}
        findings={shown}
        toolbar={toolbar}
        showStatus={filters.status === 'all'}
        empty={
          findings.length === 0 ? (
            <EmptyState title="No findings">This assessment found nothing to fix for its target version.</EmptyState>
          ) : (
            <EmptyState title={narrowed ? 'No findings match these filters' : 'No open findings'}>
              {narrowed
                ? 'Change or clear the filters to see more.'
                : 'Every finding of this assessment is resolved. Set Status to "Open and resolved" to see them.'}
            </EmptyState>
          )
        }
      />
    </>
  );
}
