import { describe, expect, it } from 'vitest';

import { formatRisk, riskBand } from './risk';

describe('riskBand', () => {
  it('uses 0.3 to 0.6 low, 0.6 to 0.8 investigate, 0.8 and above high', () => {
    expect([0.3, 0.45, 0.599].map(riskBand)).toEqual(['low', 'low', 'low']);
    expect([0.6, 0.7, 0.799].map(riskBand)).toEqual(['investigate', 'investigate', 'investigate']);
    expect([0.8, 0.84, 1].map(riskBand)).toEqual(['high', 'high', 'high']);
  });

  it('formats two decimals', () => {
    expect(formatRisk(0.8)).toBe('0.80');
  });
});
