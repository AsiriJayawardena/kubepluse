import { Button, SkeletonPlaceholder } from '@carbon/react';
import { ChartLine, Table } from '@carbon/icons-react';
import { lazy, Suspense, useId, useMemo, useState } from 'react';

import { formatTimestamp } from '../../lib/format';
import { formatSeriesValue } from '../../lib/seriesFormat';
import type { TimeWindow } from '../../lib/timeWindow';
import { RISK_BAND_LABEL, formatRisk, riskBand } from '../../lib/risk';
import { colorScale, contextColor, paletteSlots, riskColors } from '../../theme/palette';
import { useTheme } from '../../theme/theme-context';
import { kpTokens, type ResolvedTheme } from '../../theme/tokens';
import { EmptyState, Loading } from '../data/states';
import { Notice } from '../feedback';
import { describeSeriesError } from './seriesErrors';
import type { StepMarker, ValueThreshold } from './chartOptions';
import type { DetectionMarker } from './detectionMarkers';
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
  /** The window shown, for the empty state and the chart's spoken label. */
  window: Pick<TimeWindow, 'description'>;
  /** Fixed value domain, for ratios. */
  domain?: readonly [number, number];
  /** Upgrade windows, drawn as markers. */
  markers?: readonly Interval[];
  /** Detections to mark, coloured by risk band (components/charts/detectionMarkers.ts). */
  detections?: readonly DetectionMarker[];
  /** Which series come first when there are more than four (small multiples). */
  order?: MultipleOrder;
  /** Plain-text notes under the chart, such as probes that are not reported. */
  notes?: readonly string[];
  /** Series colours for a single chart; palette slots in order by default. A module-level function. */
  colorsFor?: (theme: ResolvedTheme, seriesNames: readonly string[]) => Record<string, string>;
  /** Rollout steps, drawn as labelled vertical lines (the active one in --kp-accent). Pass a stable reference. */
  steps?: readonly StepMarker[];
  /** Labelled horizontal context lines (risk thresholds). Pass a stable reference. */
  valueThresholds?: readonly ValueThreshold[];
  /** Draw a filled area (risk over time). */
  area?: boolean;
  /** The empty state's text, when the default (no samples in the metrics store) doesn't fit. */
  empty?: { title: string; body: string };
}

const NO_MARKERS: readonly Interval[] = [];
const NO_DETECTIONS: readonly DetectionMarker[] = [];
const NO_STEPS: readonly StepMarker[] = [];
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
  detections = NO_DETECTIONS,
  order = 'lowest-first',
  notes = [],
  colorsFor = colorScale,
  steps = NO_STEPS,
  valueThresholds,
  area = false,
  empty,
}: SeriesPanelProps) {
  const headingId = useId();
  const [asTable, setAsTable] = useState(false);
  const { carbonTheme, resolved } = useTheme();
  const layout = useMemo(() => layoutSeries(series, order), [series, order]);
  // Same object while the names and theme are unchanged, so the memoized canvas is not redrawn.
  const names = layout.series.map((s) => s.name).join('\u0000');
  const colors = useMemo(
    // Small multiples colour each chart themselves; the four-series limit applies to one chart only.
    () => (layout.mode === 'single' ? colorsFor(resolved, names ? names.split('\u0000') : []) : {}),
    [resolved, names, layout.mode, colorsFor],
  );
  const accent = kpTokens[resolved]['--kp-accent'];
  const ready = status.state === 'ready' && hasData(series);

  return (
    <section
      className={`kp-chart${status.state === 'unavailable' ? ' kp-chart--muted' : ''}`}
      aria-labelledby={headingId}
    >
      <div className="kp-chart__header">
        <div className="kp-chart__heading">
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
            empty ? (
              <EmptyState title={empty.title}>{empty.body}</EmptyState>
            ) : (
              <EmptyState title="No data in this window">
                The metrics store has no samples for {title.toLowerCase()} in the {window.description.toLowerCase()}. The
                agent may not be reporting yet.
              </EmptyState>
            )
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
                    detections={detections}
                    bandColors={riskColors[resolved]}
                    steps={steps}
                    accentColor={accent}
                    valueThresholds={valueThresholds}
                    area={area}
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
                        detections={detections}
                        bandColors={riskColors[resolved]}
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
          {steps.length > 0 ? <p className="kp-chart__note">{stepNote(steps)}</p> : null}
          {detections.length > 0 ? <p className="kp-chart__note">{detectionNote(detections)}</p> : null}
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
  detections,
  bandColors,
}: {
  series: ChartSeries;
  unit: string;
  carbonTheme: 'g100' | 'g10';
  color: string;
  markerColor: string;
  domain?: readonly [number, number];
  markers: readonly Interval[];
  detections: readonly DetectionMarker[];
  bandColors: (typeof riskColors)['dark'];
}) {
  const last = latest(series);
  const one = useMemo(() => [series], [series]);
  const colors = useMemo(() => ({ [series.name]: color }), [series.name, color]);
  // One chart per node: only that node's detections.
  const mine = useMemo(() => detections.filter((d) => d.entity === series.name), [detections, series.name]);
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
        detections={mine}
        bandColors={bandColors}
        compact
      />
    </figure>
  );
}

/** The same information as the coloured lines, in text. */
function detectionNote(detections: readonly DetectionMarker[]): string {
  const top = detections.reduce((a, b) => (b.risk > a.risk ? b : a));
  return `${detections.length} ${detections.length === 1 ? 'detection is' : 'detections are'} marked on the chart; the highest is ${RISK_BAND_LABEL[riskBand(top.risk)].toLowerCase()} risk (${formatRisk(top.risk)}): ${top.detail}`;
}

/** The step lines in text: how many, and which one is current. */
function stepNote(steps: readonly StepMarker[]): string {
  const active = steps.find((s) => s.active);
  const count = `${steps.length} rollout ${steps.length === 1 ? 'step is' : 'steps are'} marked on the chart at their start`;
  return active
    ? `${count}; the current step, ${active.label}, started ${formatTimestamp(active.ts.toISOString()) ?? ''}.`
    : `${count}.`;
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
