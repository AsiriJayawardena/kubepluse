import { Button, SkeletonPlaceholder } from '@carbon/react';
import { ChartLine, Table } from '@carbon/icons-react';
import { lazy, Suspense, useId, useMemo, useState } from 'react';

import { formatTimestamp } from '../../lib/format';
import { formatSeriesValue } from '../../lib/seriesFormat';
import type { TimeWindow } from '../../lib/timeWindow';
import { colorScale, contextColor, paletteSlots } from '../../theme/palette';
import { useTheme } from '../../theme/theme-context';
import { EmptyState, Loading } from '../data/states';
import { Notice } from '../feedback';
import { describeSeriesError } from './seriesErrors';
import { hasData, latest, layoutSeries, type ChartSeries, type Interval, type MultipleOrder } from './seriesModel';
import { SeriesTable } from './SeriesTable';

// The charting library is a separate chunk, fetched when the first chart renders.
const ChartCanvas = lazy(() => import('./ChartCanvas'));

export type PanelStatus =
  | { state: 'loading' }
  /** Nothing to show: the request failed. */
  | { state: 'error'; error: unknown }
  /** `stale`: a refresh failed, so the last data is still shown. */
  | { state: 'ready'; stale?: { error: unknown; updatedAt: number } }
  /** The feature has no samples in the cluster (availability `missing`); no request is made. */
  | { state: 'unavailable'; reason: string };

export interface SeriesPanelProps {
  title: string;
  description?: string;
  status: PanelStatus;
  series: readonly ChartSeries[];
  /** Unit from core's response (`ratio`, `seconds`, `cores`, `bytes`). */
  unit: string | null;
  window: TimeWindow;
  /** Fixed value domain, for ratios. */
  domain?: readonly [number, number];
  /** Upgrade windows, drawn as markers. */
  markers?: readonly Interval[];
  /** Which series come first when there are more than four (small multiples). */
  order?: MultipleOrder;
  /** Plain-text notes under the chart, such as probes that are not reported. */
  notes?: readonly string[];
}

const NO_MARKERS: readonly Interval[] = [];
const CHART_HEIGHT = '260px';
const MULTIPLE_HEIGHT = '150px';

/**
 * A chart card (docs/specs/ui-design.md, "Charts"): an accessible title, a Carbon Charts line chart
 * themed from ThemeProvider with palette slots, a "View as table" toggle, and a Notice (never a
 * blank chart) for loading, empty, error, stale and unavailable states. More than four series
 * become small multiples.
 */
export function SeriesPanel({
  title,
  description,
  status,
  series,
  unit,
  window,
  domain,
  markers = NO_MARKERS,
  order = 'lowest-first',
  notes = [],
}: SeriesPanelProps) {
  const headingId = useId();
  const [asTable, setAsTable] = useState(false);
  const { carbonTheme, resolved } = useTheme();
  const layout = useMemo(() => layoutSeries(series, order), [series, order]);
  // Same object while the names and theme are unchanged, so the memoized canvas is not redrawn.
  const names = layout.series.map((s) => s.name).join('\u0000');
  const colors = useMemo(
    // Small multiples colour each chart themselves; the four-series limit applies to one chart only.
    () => (layout.mode === 'single' ? colorScale(resolved, names ? names.split('\u0000') : []) : {}),
    [resolved, names, layout.mode],
  );
  const ready = status.state === 'ready' && hasData(series);

  return (
    <section
      className={`kp-chart${status.state === 'unavailable' ? ' kp-chart--muted' : ''}`}
      aria-labelledby={headingId}
    >
      <div className="kp-chart__header">
        <div>
          <h3 id={headingId} className="kp-chart__title">
            {title}
          </h3>
          {description ? <p className="kp-chart__description">{description}</p> : null}
        </div>
        {ready ? (
          <Button
            kind="ghost"
            size="sm"
            renderIcon={asTable ? ChartLine : Table}
            aria-pressed={asTable}
            onClick={() => setAsTable((v) => !v)}
          >
            {asTable ? 'View as chart' : 'View as table'}
          </Button>
        ) : null}
      </div>

      {status.state === 'loading' ? (
        <Loading what={`${title} chart`}>
          <SkeletonPlaceholder className="kp-chart__skeleton" />
        </Loading>
      ) : status.state === 'unavailable' ? (
        <p className="kp-chart__unavailable">{status.reason}</p>
      ) : status.state === 'error' ? (
        <ErrorNotice error={status.error} />
      ) : (
        <>
          {status.stale ? <StaleNotice error={status.stale.error} updatedAt={status.stale.updatedAt} /> : null}
          {!hasData(series) ? (
            <EmptyState title="No data in this window">
              The metrics store has no samples for {title.toLowerCase()} in the {window.description.toLowerCase()}. The
              agent may not be reporting yet.
            </EmptyState>
          ) : asTable ? (
            <SeriesTable label={`${title}, data table`} series={layout.series} unit={unit ?? ''} />
          ) : (
            <div role="group" aria-label={`${title}: ${window.description.toLowerCase()}. Use View as table for the values.`}>
              <Suspense fallback={<SkeletonPlaceholder className="kp-chart__skeleton" />}>
                {layout.mode === 'single' ? (
                  <ChartCanvas
                    series={layout.series}
                    unit={unit ?? ''}
                    theme={carbonTheme}
                    colors={colors}
                    markerColor={contextColor[resolved]}
                    height={CHART_HEIGHT}
                    domain={domain}
                    markers={markers}
                  />
                ) : (
                  <div className="kp-chart__multiples">
                    {layout.series.map((s) => (
                      <Multiple
                        key={s.name}
                        series={s}
                        unit={unit ?? ''}
                        carbonTheme={carbonTheme}
                        color={paletteSlots[resolved][0]}
                        markerColor={contextColor[resolved]}
                        domain={domain}
                        markers={markers}
                      />
                    ))}
                  </div>
                )}
              </Suspense>
              {layout.omitted > 0 ? (
                <p className="kp-chart__note">
                  {layout.omitted} more {layout.omitted === 1 ? 'node is' : 'nodes are'} not drawn. Showing the{' '}
                  {layout.series.length} with the {order === 'lowest-first' ? 'lowest' : 'highest'} values.
                </p>
              ) : null}
            </div>
          )}
          {markers.length > 0 ? <p className="kp-chart__note">{markerNote(markers)}</p> : null}
          {notes.map((note) => (
            <p key={note} className="kp-chart__note">
              {note}
            </p>
          ))}
        </>
      )}
    </section>
  );
}

function Multiple({
  series,
  unit,
  carbonTheme,
  color,
  markerColor,
  domain,
  markers,
}: {
  series: ChartSeries;
  unit: string;
  carbonTheme: 'g100' | 'g10';
  color: string;
  markerColor: string;
  domain?: readonly [number, number];
  markers: readonly Interval[];
}) {
  const last = latest(series);
  const one = useMemo(() => [series], [series]);
  const colors = useMemo(() => ({ [series.name]: color }), [series.name, color]);
  return (
    <figure className="kp-chart__multiple">
      <figcaption className="kp-chart__multiple-caption">
        <span>{series.name}</span>
        {last ? <span className="kp-num kp-muted">{formatSeriesValue(last.value, unit)}</span> : null}
      </figcaption>
      <ChartCanvas
        series={one}
        unit={unit}
        theme={carbonTheme}
        colors={colors}
        markerColor={markerColor}
        height={MULTIPLE_HEIGHT}
        domain={domain}
        markers={markers}
        compact
      />
    </figure>
  );
}

function markerNote(markers: readonly Interval[]): string {
  const parts = markers.slice(-3).map((m) => {
    const start = formatTimestamp(m.start.toISOString()) ?? '';
    return m.ongoing ? `from ${start} (still active)` : `${start} to ${formatTimestamp(m.end.toISOString()) ?? ''}`;
  });
  return `Upgrade window marked on the chart: ${parts.join('; ')}.`;
}

function ErrorNotice({ error }: { error: unknown }) {
  const problem = describeSeriesError(error);
  return <Notice kind={problem.notice} title={problem.title} body={problem.body} onLayer />;
}

function StaleNotice({ error, updatedAt }: { error: unknown; updatedAt: number }) {
  const problem = describeSeriesError(error);
  const updated = formatTimestamp(new Date(updatedAt).toISOString()) ?? 'an earlier refresh';
  return (
    <Notice
      kind="warning"
      title="Showing stale data"
      body={`${problem.title}. Last updated ${updated}.`}
      onLayer
    />
  );
}
