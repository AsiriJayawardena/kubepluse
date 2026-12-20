import { Select, SelectItem } from '@carbon/react';
import { memo, useState } from 'react';

import type { Detection } from '../../api/detections';
import { failureRateFeature, PROBES, REASON_NAME, type FailureReason } from '../../components/charts/featureGroups';
import { NodeSeriesChart, type SeriesSpec } from '../../components/charts/SeriesCharts';
import type { Interval } from '../../components/charts/seriesModel';
import type { TimeWindow } from '../../lib/timeWindow';

const RATIO_DOMAIN = [0, 1] as const;

/** At most four series per chart (docs/specs/ui-design.md, "Charts"), so the five reasons are split. */
const MAIN_REASONS: readonly FailureReason[] = ['timeout', 'dns', 'refused', 'http_status'];
const OTHER_REASONS: readonly FailureReason[] = ['other'];

const specsFor = (probe: string, reasons: readonly FailureReason[]): SeriesSpec[] =>
  reasons.map((r) => ({ feature: failureRateFeature(probe, r), name: REASON_NAME[r] }));

/** The reason breakdown of one probe's failures, with a probe menu. */
// memo: the page clock re-renders the parent every few seconds; the charts must not follow.
export const ProbeFailureReasons = memo(function ProbeFailureReasons({
  node,
  window,
  markers,
  detections,
}: {
  node: string;
  window: TimeWindow;
  markers?: readonly Interval[];
  detections: readonly Detection[] | null;
}) {
  const [probe, setProbe] = useState<string>(PROBES[1]?.id ?? 'cross_node_pod');
  const name = PROBES.find((p) => p.id === probe)?.name ?? probe;
  return (
    <>
      <div className="kp-chart-toolbar">
        <Select id="kp-failure-probe" labelText="Failure reasons for" size="sm" value={probe} onChange={(e) => setProbe(e.target.value)}>
          {PROBES.map((p) => (
            <SelectItem key={p.id} value={p.id} text={p.name} />
          ))}
        </Select>
      </div>
      <div className="kp-chart-grid">
        <NodeSeriesChart
          node={node}
          window={window}
          title={`Failure reasons: ${name}`}
          description={`Share of ${name} probes that failed, by reason. With "Other failures" the reasons add up to the probe's failure rate.`}
          specs={specsFor(probe, MAIN_REASONS)}
          domain={RATIO_DOMAIN}
          markers={markers}
          detections={detections}
        />
        <NodeSeriesChart
          node={node}
          window={window}
          title={`Other failures: ${name}`}
          description={`Failures of ${name} probes with none of the named reasons.`}
          specs={specsFor(probe, OTHER_REASONS)}
          domain={RATIO_DOMAIN}
          markers={markers}
          detections={detections}
        />
      </div>
    </>
  );
});
