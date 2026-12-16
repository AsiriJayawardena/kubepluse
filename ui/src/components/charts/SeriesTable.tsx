import { Button } from '@carbon/react';
import { useMemo, useState } from 'react';

import { formatTimestamp } from '../../lib/format';
import { formatSeriesValue } from '../../lib/seriesFormat';
import { KpTable, type Column } from '../data/KpTable';
import { EmptyState } from '../data/states';
import { pivotRows, type ChartSeries, type TableRow } from './seriesModel';

const PAGE = 50;

/**
 * The data-table alternative to a chart (docs/specs/ui-design.md, "Accessibility"): one row per
 * timestamp, newest first, one column per series, in the same units as the chart. Shows 50 rows at
 * a time.
 */
export function SeriesTable({ label, series, unit }: { label: string; series: readonly ChartSeries[]; unit: string }) {
  const rows = useMemo(() => pivotRows(series), [series]);
  const [shown, setShown] = useState(PAGE);

  const columns = useMemo<Column<TableRow>[]>(
    () => [
      {
        key: 'time',
        header: 'Time',
        render: (row) => formatTimestamp(row.time) ?? row.time,
        sortValue: (row) => row.time,
      },
      ...series.map<Column<TableRow>>((s) => ({
        key: `s:${s.name}`,
        header: s.name,
        render: (row) => {
          const value = row.values[s.name];
          return value === undefined ? <span className="kp-muted">No sample</span> : <span className="kp-num">{formatSeriesValue(value, unit)}</span>;
        },
        sortValue: (row) => row.values[s.name],
      })),
    ],
    [series, unit],
  );

  return (
    <div className="kp-chart__table">
      <KpTable<TableRow>
        label={label}
        columns={columns}
        rows={rows.slice(0, shown)}
        rowKey={(row) => row.time}
        initialSort={{ key: 'time', direction: 'DESC' }}
        size="sm"
        empty={<EmptyState title="No samples">The metrics store has no samples in this window.</EmptyState>}
      />
      {rows.length > shown ? (
        <div className="kp-chart__more">
          <span className="kp-muted">
            Showing the latest {shown} of {rows.length} samples.
          </span>
          <Button kind="ghost" size="sm" onClick={() => setShown((n) => n + PAGE)}>
            Show more
          </Button>
        </div>
      ) : null}
    </div>
  );
}
