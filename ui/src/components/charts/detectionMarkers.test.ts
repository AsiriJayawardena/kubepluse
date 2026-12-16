import { describe, expect, it } from 'vitest';

import { cpuDetection, podProbeDetection, readyDetection } from '../../test/fixtures';
import { buildChartOptions } from './chartOptions';
import { detectionLabel, MAX_DETECTION_MARKERS, markersForFeatures } from './detectionMarkers';
import type { Detection } from '../../api/detections';

const RANGE = { from: new Date('2026-12-15T12:50:00Z'), to: new Date('2026-12-15T13:00:00Z') };

describe('markersForFeatures', () => {
  it('marks a detection on the chart whose feature a signal names in series_feature', () => {
    const probe = markersForFeatures([podProbeDetection, cpuDetection, readyDetection], ['probe_success:cross_node_pod'], RANGE);
    expect(probe.map((m) => m.id)).toEqual(['d_hw_1']);
    const cpu = markersForFeatures([podProbeDetection, cpuDetection, readyDetection], ['node_cpu'], RANGE);
    expect(cpu.map((m) => m.id)).toEqual(['d_rules_1']);
  });

  it('never marks a detection whose signals have series_feature null (node_ready, agent_silent, pending_pods)', () => {
    expect(markersForFeatures([readyDetection], ['node_cpu', 'node_memory', 'pod_restarts'], RANGE)).toEqual([]);
  });

  it('matches any of a chart\'s features, such as the four probes', () => {
    const features = ['probe_success:cross_node_host', 'probe_success:cross_node_pod', 'probe_success:dns', 'probe_success:large_payload'];
    expect(markersForFeatures([podProbeDetection], features, RANGE)).toHaveLength(1);
  });

  it('drops detections outside the data range, so the axis is not stretched', () => {
    const early: Detection = { ...cpuDetection, id: 'd_early', ts: '2026-12-14T00:00:00Z' };
    expect(markersForFeatures([early, cpuDetection], ['node_cpu'], RANGE).map((m) => m.id)).toEqual(['d_rules_1']);
    expect(markersForFeatures([cpuDetection], ['node_cpu'], null)).toEqual([]);
    expect(markersForFeatures(null, ['node_cpu'], RANGE)).toEqual([]);
  });

  it('carries the band, a short label and the explanation', () => {
    const [m] = markersForFeatures([podProbeDetection], ['probe_success:cross_node_pod'], RANGE);
    expect(m).toMatchObject({ band: 'high', entity: 'cp-1', detail: podProbeDetection.explanation });
    expect(m?.label).toBe('Holt-Winters: high risk 0.84');
    expect(detectionLabel(cpuDetection)).toBe('Rules: investigate risk 0.65');
  });

  it('keeps the newest markers when there are too many, in time order', () => {
    const many = Array.from({ length: 20 }, (_, i): Detection => ({
      ...cpuDetection,
      id: `d${i}`,
      ts: new Date(Date.UTC(2026, 11, 15, 12, 50, i * 20)).toISOString(),
    }));
    const markers = markersForFeatures(many, ['node_cpu'], RANGE);
    expect(markers).toHaveLength(MAX_DETECTION_MARKERS);
    expect(markers.at(-1)?.id).toBe('d19');
    expect(markers[0]!.ts.getTime()).toBeLessThan(markers.at(-1)!.ts.getTime());
  });
});

describe('detection thresholds on the chart', () => {
  it('draws one labelled line per marker, coloured by its band, with the explanation in the tooltip', () => {
    const markers = markersForFeatures([podProbeDetection, cpuDetection], ['probe_success:cross_node_pod', 'node_cpu'], RANGE);
    const options = buildChartOptions({
      series: [],
      unit: 'ratio',
      theme: 'g100',
      colors: {},
      markerColor: 'context',
      height: '1px',
      detections: markers,
      bandColors: { low: 'yellow', investigate: 'orange', high: 'red' },
    });
    const lines = options.axes?.bottom?.thresholds ?? [];
    expect(lines.map((t) => [t.label, t.fillColor])).toEqual([
      ['Rules: investigate risk 0.65', 'orange'],
      ['Holt-Winters: high risk 0.84', 'red'],
    ]);
    expect(lines[1]?.valueFormatter?.(lines[1].value)).toContain(podProbeDetection.explanation);
  });

  it('keeps upgrade-window lines alongside detection lines', () => {
    const options = buildChartOptions({
      series: [],
      unit: 'ratio',
      theme: 'g10',
      colors: {},
      markerColor: 'context',
      height: '1px',
      markers: [{ start: new Date('2026-12-15T12:51:00Z'), end: new Date('2026-12-15T12:52:00Z'), ongoing: false }],
      detections: markersForFeatures([cpuDetection], ['node_cpu'], RANGE),
      bandColors: { low: 'y', investigate: 'o', high: 'r' },
    });
    expect(options.axes?.bottom?.thresholds).toHaveLength(3);
  });
});
