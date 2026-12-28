import { describe, expect, it } from 'vitest';
import type { SeriesFeatureList } from '../../api/types';
import { metricsStoreView } from './overviewModel';

const catalogue = (...availability: string[]): SeriesFeatureList => ({
  items: availability.map((a, i) => ({ feature: `feature_${i}`, unit: 'ratio', description: '', availability: a })),
  checked_at: null,
});

describe('the metrics store on the overview', () => {
  it('shows no count before the store has answered', () => {
    expect(metricsStoreView(catalogue('unknown', 'unknown'), null)).toEqual({
      value: null,
      state: 'unknown',
      label: 'Not checked yet',
      detail: 'Core tries again every minute until the store answers.',
    });
  });

  it('counts the series that have data and names the missing ones', () => {
    expect(metricsStoreView(catalogue('available', 'missing', 'missing'), null)).toMatchObject({ value: '1 / 3', state: 'investigate', label: '2 series have no recent data' });
    expect(metricsStoreView(catalogue('available', 'available'), null)).toMatchObject({ value: '2 / 2', state: 'ok', label: 'Receiving data' });
  });
});
