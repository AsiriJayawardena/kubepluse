import type { SeriesFeatureList } from '../../api/types';
import type { StateKind } from '../../components/status/StateLabel';
import { describeSeriesError } from '../../components/charts/seriesErrors';

export interface MetricsStoreView {
  /** "8 / 9": catalogue series with a sample in the last 5 minutes, or null when unknown. */
  value: string | null;
  state: StateKind;
  label: string;
  detail: string;
}

/**
 * The metrics store's health as the overview shows it, from the series catalogue's availability
 * (docs/specs/api.md, "Series catalogue": `available`, `missing` or `unknown`). It says what core
 * observed, never more: a missing series is named as missing, not as a broken store.
 */
export function metricsStoreView(features: SeriesFeatureList | undefined, error: unknown): MetricsStoreView {
  if (error && !features) {
    const problem = describeSeriesError(error);
    const state: StateKind = problem.kind === 'not-configured' || problem.kind === 'unsupported' ? 'unknown' : 'investigate';
    return { value: null, state, label: problem.title, detail: problem.body };
  }
  if (!features) return { value: null, state: 'progress', label: 'Checking', detail: 'Loading the series catalogue.' };
  const total = features.items.length;
  const available = features.items.filter((f) => f.availability === 'available').length;
  const missing = features.items.filter((f) => f.availability === 'missing').length;
  const value = `${available} / ${total}`;
  if (total === 0) return { value: null, state: 'unknown', label: 'No series in the catalogue', detail: 'Core lists no series.' };
  if (available === 0 && missing === 0) {
    return { value: null, state: 'unknown', label: 'Not checked yet', detail: 'Core tries again every minute until the store answers.' };
  }
  if (missing > 0) {
    return {
      value,
      state: 'investigate',
      label: `${missing} ${missing === 1 ? 'series has' : 'series have'} no recent data`,
      detail: 'Series with a sample in the last 5 minutes.',
    };
  }
  return { value, state: 'ok', label: 'Receiving data', detail: 'Series with a sample in the last 5 minutes.' };
}
