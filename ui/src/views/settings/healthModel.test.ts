import { describe, expect, it } from 'vitest';

import type { Readiness } from '../../api/types';
import { readyzFailingFixture, readyzFixture } from '../../test/fixtures';
import { eventsFailureText, problems, readHealth } from './healthModel';

const byId = (health: ReturnType<typeof readHealth>, id: string) => {
  const check = health.checks.find((c) => c.id === id);
  if (!check) throw new Error(`no check ${id}`);
  return check;
};

describe('readHealth', () => {
  it('reads a healthy core: every check ok, nothing to explain', () => {
    const health = readHealth(readyzFixture);
    expect(health.ready).toBe(true);
    expect(health.checks.map((c) => [c.id, c.state])).toEqual([
      ['informers', 'ok'],
      ['store', 'ok'],
      ['metrics_store', 'ok'],
      ['leader', 'ok'],
      ['loops', 'ok'],
      ['detectors', 'ok'],
      ['incidents', 'ok'],
      ['events', 'ok'],
    ]);
    expect(health.checks.every((c) => c.explanation === null)).toBe(true);
    expect(problems(health)).toEqual([]);
    expect(health.costs.map((c) => c.detector)).toEqual(['rules', 'holt-winters']);
    expect(health.config).toEqual({ detectors: true, incidents: true, rolloutTracking: true, metricsStore: true });
  });

  it('explains each failing check and orders the gating ones first', () => {
    const health = readHealth(readyzFailingFixture);
    expect(health.ready).toBe(false);
    expect(byId(health, 'store')).toMatchObject({ state: 'failed', gates: true, label: 'Not reachable' });
    expect(byId(health, 'loops')).toMatchObject({ state: 'failed', gates: true });
    expect(byId(health, 'metrics_store')).toMatchObject({ state: 'investigate', gates: false });
    expect(byId(health, 'detectors')).toMatchObject({ state: 'investigate', label: 'Skipping windows' });
    expect(byId(health, 'events')).toMatchObject({ state: 'investigate', label: 'Cannot read Events' });
    for (const id of ['store', 'loops', 'metrics_store', 'detectors', 'events']) expect(byId(health, id).explanation).toBeTruthy();
    expect(health.featureErrors).toEqual([{ feature: 'node_cpu/node', kind: 'timeout' }]);
    const order = problems(health).map((c) => c.id);
    expect(order.slice(0, 2).sort()).toEqual(['loops', 'store']);
  });

  it('reads a missing or odd check as "Not reported" instead of throwing', () => {
    // An older or newer core may leave a check out or add one; the types say they are all there.
    const odd = { ready: true, checks: { brand_new: { x: 1 } } } as unknown as Readiness;
    const health = readHealth(odd);
    expect(byId(health, 'informers')).toMatchObject({ state: 'unknown', label: 'Not reported' });
    expect(byId(health, 'store')).toMatchObject({ state: 'unknown', label: 'Not reported' });
    expect(byId(health, 'detectors')).toMatchObject({ state: 'unknown', label: 'Not reported' });
    expect(health.unknown).toEqual(['brand_new']);
  });

  it('says a standby replica and an unconfigured metrics store are not faults', () => {
    const health = readHealth({
      ready: true,
      checks: {
        ...readyzFixture.checks,
        leader: false,
        metrics_store: { ok: true, checked: false, configured: false },
        detectors: { ...readyzFixture.checks.detectors, enabled: false },
      },
    });
    expect(byId(health, 'leader')).toMatchObject({ state: 'ok', label: 'Standby' });
    expect(byId(health, 'metrics_store')).toMatchObject({ state: 'unknown', label: 'Not configured' });
    expect(byId(health, 'detectors')).toMatchObject({ state: 'unknown', label: 'Off' });
    expect(problems(health)).toEqual([]);
  });

  it('turns an Events list failure into advice', () => {
    expect(eventsFailureText('forbidden')).toMatch(/ClusterRole/);
    expect(eventsFailureText('boom')).toMatch(/boom/);
  });
});

describe('readHealth: late windows, address mode and the NodeReport fallback', () => {
  const withChecks = (patch: (c: NonNullable<Readiness['checks']>) => void): Readiness => {
    const copy = structuredClone(readyzFixture);
    patch(copy.checks);
    return copy;
  };
  const fact = (health: ReturnType<typeof readHealth>, id: string, label: string) =>
    byId(health, id).facts.find((f) => f.label === label)?.value;

  it('shows nothing extra for a healthy core', () => {
    const health = readHealth(readyzFixture);
    expect(fact(health, 'detectors', 'Late windows')).toBeUndefined();
    expect(fact(health, 'detectors', 'NodeReport fallback')).toBeUndefined();
    expect(fact(health, 'metrics_store', 'Reached')).toBeUndefined();
  });

  it('reports windows waiting to be scored and the oldest', () => {
    const health = readHealth(
      withChecks((c) => {
        c.detectors!.backfill = { pending: 4, oldest: '2026-12-15T10:52:00Z', scored: 0 };
      }),
    );
    expect(fact(health, 'detectors', 'Late windows')).toBe('4 windows waiting to be scored, oldest 2026-12-15 10:52:00 UTC');
  });

  it('words the three address modes and never an address', () => {
    const mode = (address: NonNullable<Readiness['checks']['metrics_store']>['address']) =>
      fact(
        readHealth(
          withChecks((c) => {
            c.metrics_store!.address = address;
          }),
        ),
        'metrics_store',
        'Reached',
      );
    expect(mode({ mode: 'service' })).toBe('via Service IP (DNS not used)');
    expect(mode({ mode: 'dns' })).toBe('DNS');
    expect(mode({ mode: 'dns_cached', stale_seconds: 90 })).toBe('DNS (cached answer, 90 s old)');
    expect(mode({ mode: null })).toBeUndefined();
  });

  it('says how many nodes took probe values from NodeReports', () => {
    const health = readHealth(
      withChecks((c) => {
        c.detectors!.fallback = { enabled: true, filled: { 'probe_success:dns': 2, 'probe_success:cross_node_pod': 3 } };
      }),
    );
    expect(fact(health, 'detectors', 'NodeReport fallback')).toBe('probe values from NodeReports for 3 nodes (metrics store had no samples)');
    const none = readHealth(
      withChecks((c) => {
        c.detectors!.fallback = { enabled: true, filled: {} };
      }),
    );
    expect(fact(none, 'detectors', 'NodeReport fallback')).toBeUndefined();
  });
});
