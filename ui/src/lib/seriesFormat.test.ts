import { describe, expect, it } from 'vitest';

import { formatBytes, formatCores, formatSeconds, formatSeriesValue, unitAxisTitle } from './seriesFormat';

describe('formatSeriesValue', () => {
  it('formats ratios as percentages', () => {
    expect(formatSeriesValue(1, 'ratio')).toBe('100%');
    expect(formatSeriesValue(0.985, 'ratio')).toBe('98.5%');
    expect(formatSeriesValue(0, 'ratio')).toBe('0%');
  });

  it('formats seconds as milliseconds below one second', () => {
    expect(formatSeriesValue(0.0042, 'seconds')).toBe('4.2 ms');
    expect(formatSeriesValue(0.12, 'seconds')).toBe('120 ms');
    expect(formatSeriesValue(1.5, 'seconds')).toBe('1.5 s');
    expect(formatSeconds(12.34)).toBe('12.3 s');
  });

  it('formats cores', () => {
    expect(formatSeriesValue(0.25, 'cores')).toBe('0.25 cores');
    expect(formatCores(12.34)).toBe('12.3 cores');
    expect(formatCores(1)).toBe('1 core');
  });

  it('formats bytes as KiB, MiB or GiB', () => {
    expect(formatSeriesValue(1.5 * 1024 ** 3, 'bytes')).toBe('1.5 GiB');
    expect(formatSeriesValue(20 * 1024 ** 3, 'bytes')).toBe('20 GiB');
    expect(formatBytes(512 * 1024 ** 2)).toBe('512 MiB');
    expect(formatBytes(2048)).toBe('2 KiB');
    expect(formatBytes(12)).toBe('12 B');
  });

  it('spells out booleans', () => {
    expect(formatSeriesValue(1, 'bool')).toBe('Active');
    expect(formatSeriesValue(0, 'bool')).toBe('Inactive');
  });

  it('falls back to a number and the unit string', () => {
    expect(formatSeriesValue(3, 'restarts')).toBe('3 restarts');
    expect(formatSeriesValue(3.456, null)).toBe('3.46');
  });
});

describe('unitAxisTitle', () => {
  it('names the axis by unit', () => {
    expect(unitAxisTitle('ratio')).toBe('Share');
    expect(unitAxisTitle('bytes')).toBe('Memory');
    expect(unitAxisTitle(null)).toBe('Value');
  });
});
