import { Button, Column, Grid, InlineLoading, Select, SelectItem } from '@carbon/react';
import { useMemo, useState } from 'react';
import { useSearchParams } from 'react-router';

import { useNodes } from '../../api/hooks';
import { useDetections, type DetectionFilters } from '../../api/hooks/detections';
import { DataNotices } from '../../components/data/DataNotices';
import { ResponsiveFilters } from '../../components/data/ResponsiveFilters';
import { EmptyState, Loads, TableLoading } from '../../components/data/states';
import { viewOf } from '../../components/data/viewOf';
import { PageHeader } from '../../components/shell/PageHeader';
import { INVESTIGATE_RISK, PAUSE_RISK, RISK_FLOOR } from '../../lib/risk';
import { useNow } from '../../lib/useNow';
import { DetectionsTable } from './DetectionsTable';

const RISKS = [
  { value: String(RISK_FLOOR), label: 'All (low and above)' },
  { value: String(INVESTIGATE_RISK), label: 'Investigate and high' },
  { value: String(PAUSE_RISK), label: 'High only' },
] as const;

const DETECTORS = [
  { value: '', label: 'All detectors' },
  { value: 'rules', label: 'Rules' },
  { value: 'holt-winters', label: 'Holt-Winters' },
] as const;

const WINDOWS = [
  { hours: 1, label: 'Last hour' },
  { hours: 6, label: 'Last 6 hours' },
  { hours: 24, label: 'Last 24 hours' },
  { hours: 24 * 7, label: 'Last 7 days' },
] as const;

/**
 * Route `/detections`: what the detectors flagged, newest first, with risk, detector, node and
 * time-window filters and cursor paging. `?min_risk=0.6` and `?entity=<node>` pre-set the filters
 * (the overview tile uses them). Updates live from SSE `detection.created`.
 */
export function DetectionsView() {
  const [params] = useSearchParams();
  const [minRisk, setMinRisk] = useState(params.get('min_risk') ?? String(RISK_FLOOR));
  const [detector, setDetector] = useState(params.get('detector') ?? '');
  const [entity, setEntity] = useState(params.get('entity') ?? '');
  const [hours, setHours] = useState(24);
  const now = useNow(10_000);
  const nodes = useNodes();

  const filters = useMemo<DetectionFilters>(
    () => ({
      min_risk: Number(minRisk),
      detector: detector || undefined,
      entity: entity || undefined,
      entity_kind: entity ? 'node' : undefined,
      windowHours: hours,
    }),
    [minRisk, detector, entity, hours],
  );
  const query = useDetections(filters);
  const items = useMemo(() => query.data?.pages.flatMap((p) => p.items) ?? [], [query.data]);

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Detections"
          description="Unusual behaviour the detectors found by comparing each node with its own history, newest first. Updates live."
        />
        <ResponsiveFilters
          label="Detection filters"
          active={[minRisk !== String(RISK_FLOOR), detector !== '', entity !== '', hours !== 24].filter(Boolean).length}
        >
          <Select id="kp-det-risk" labelText="Risk" size="sm" value={minRisk} onChange={(e) => setMinRisk(e.target.value)}>
            {RISKS.map((r) => (
              <SelectItem key={r.value} value={r.value} text={r.label} />
            ))}
          </Select>
          <Select id="kp-det-detector" labelText="Detector" size="sm" value={detector} onChange={(e) => setDetector(e.target.value)}>
            {DETECTORS.map((d) => (
              <SelectItem key={d.value} value={d.value} text={d.label} />
            ))}
          </Select>
          <Select id="kp-det-node" labelText="Node" size="sm" value={entity} onChange={(e) => setEntity(e.target.value)}>
            <SelectItem value="" text="All nodes" />
            {(nodes.data?.items ?? []).map((n) => (
              <SelectItem key={n.name} value={n.name} text={n.name} />
            ))}
          </Select>
          <Select id="kp-det-window" labelText="Time window" size="sm" value={String(hours)} onChange={(e) => setHours(Number(e.target.value))}>
            {WINDOWS.map((w) => (
              <SelectItem key={w.hours} value={String(w.hours)} text={w.label} />
            ))}
          </Select>
        </ResponsiveFilters>
        <DataNotices query={query} what="detections" />
        <Loads pending={query.isPending} skeleton={<TableLoading what="detections" columns={['Time', 'Entity', 'Detector', 'Risk', 'Explanation', 'Signals']} rows={4} />}>
          {query.data ? (
            <>
              <DetectionsTable
                label="Detections"
                detections={items}
                showEntity
                now={now}
                view={viewOf(query, filters)}
                empty={
                  <EmptyState title="No unusual behaviour found">
                    No detection matches these filters in this window. Widen the window or lower the risk filter.
                  </EmptyState>
                }
              />
              {query.hasNextPage ? (
                <Button kind="tertiary" size="md" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
                  {query.isFetchingNextPage ? <InlineLoading description="Loading" /> : 'Load older detections'}
                </Button>
              ) : null}
            </>
          ) : null}
        </Loads>
      </Column>
    </Grid>
  );
}
