import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import type { Detection } from '../../api/detections';
import { cpuDetection, podProbeDetection } from '../../test/fixtures';
import { DetectionsTable } from './DetectionsTable';
import { delayText, lateDelayMinutes, lateTooltip } from './lateModel';

const late: Detection = {
  ...podProbeDetection,
  id: 'd_late_1',
  ts: '2026-12-15T10:52:00Z',
  evaluated_at: '2026-12-15T10:58:10Z',
  late: true,
  contributing_signals: [
    { feature: 'probe_dns_success', entity: 'cp-1', delta: -0.5, weight: 1, series_feature: 'probe_success:dns', source: 'nodereport' },
    { feature: 'node_ready', entity: 'cp-1', delta: -1, weight: 0.3, series_feature: null },
  ],
};

function table(detections: readonly Detection[]) {
  return render(
    <MemoryRouter>
      <DetectionsTable label="Detections" detections={detections} empty={<p>none</p>} />
    </MemoryRouter>,
  );
}

describe('late detections', () => {
  it('computes the delay and words the tooltip', () => {
    expect(lateDelayMinutes(late)).toBe(6);
    expect(delayText(0)).toBe('less than a minute');
    expect(lateTooltip(late)).toBe(
      'Scored at 2026-12-15 10:58:10 UTC, 6 min after the window, once the metrics store was reachable again',
    );
  });

  it('tags a late detection, keeps it at its window time, and says when it was scored on expand', async () => {
    table([late, cpuDetection]);
    const rows = screen.getAllByRole('row').slice(1);
    const lateRow = rows.find((r) => within(r).queryByText('Late'));
    expect(lateRow).toBeDefined();
    expect(within(lateRow!).getByText(/Scored at 2026-12-15 10:58:10 UTC, 6 min after the window, once the metrics store was reachable again/)).toBeInTheDocument();
    // The time shown is the window's ts, not evaluated_at.
    expect(within(lateRow!).getByText('2026-12-15 10:52:00 UTC')).toBeInTheDocument();
    expect(screen.getAllByText('Late')).toHaveLength(1);

    await userEvent.click(within(lateRow!).getByRole('button', { name: /was scored/ }));
    expect(await screen.findByText('Scored at')).toBeInTheDocument();
    expect(screen.getByText('6 min')).toBeInTheDocument();
    expect(screen.getByText('2026-12-15 10:58:10 UTC')).toBeInTheDocument();
  });

  it('notes a signal that came from the NodeReport, and only that one', () => {
    table([late]);
    expect(screen.getAllByText('(from NodeReport (no metrics-store sample))')).toHaveLength(1);
  });

  it('adds no Late tag and no expand column when nothing is late', () => {
    table([cpuDetection]);
    expect(screen.queryByText('Late')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /was scored/ })).not.toBeInTheDocument();
  });
});
