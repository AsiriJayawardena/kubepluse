import { describe, expect, it } from 'vitest';

import { readDetection, readDetections, readDetectionSummary, readOverviewDetections } from './detections';

describe('detection readers', () => {
  it('reads a detection and tolerates missing fields', () => {
    const d = readDetection({ id: 'd', ts: '2026-12-15T12:00:00Z', risk: 0.7, contributing_signals: [{ feature: 'f', delta: 1 }, 'junk'] });
    expect(d).toMatchObject({ id: 'd', detector: 'holt-winters', entity_kind: 'node', explanation: '', rollout_id: null });
    expect(d?.contributing_signals).toEqual([{ feature: 'f', entity: '', delta: 1, weight: 0, series_feature: null }]);
  });

  it('rejects what is not a detection', () => {
    expect(readDetection(null)).toBeNull();
    expect(readDetection({ id: 'd' })).toBeNull();
    expect(readDetections(undefined)).toBeNull();
    expect(readDetections([{ id: 'd' }, 3])).toEqual([]);
  });

  it('reads the summaries added to nodes and the overview', () => {
    expect(readDetectionSummary({ count: 2, max_risk: 0.9 })).toEqual({ count: 2, max_risk: 0.9 });
    expect(readDetectionSummary({ count: 0, max_risk: null })).toEqual({ count: 0, max_risk: null });
    expect(readDetectionSummary(undefined)).toBeNull();
    expect(readOverviewDetections({ last_24h: 5, investigate: 2, pause: 1 })).toEqual({ last_24h: 5, investigate: 2, pause: 1 });
    expect(readOverviewDetections({})).toBeNull();
  });
});
