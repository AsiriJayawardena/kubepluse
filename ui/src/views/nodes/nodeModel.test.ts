import { describe, expect, it } from 'vitest';

import { cpNode, silentNode, upgradingNode } from '../../test/fixtures';
import {
  agentState,
  canaryPeers,
  leaseAgeNow,
  probeRatios,
  readFacts,
  readReport,
  readyState,
  taintLabel,
} from './nodeModel';

describe('readFacts', () => {
  it('reads a NodeFacts record', () => {
    expect(readFacts(cpNode.facts)).toMatchObject({
      source: 'agent',
      kernel: '6.8.0-45-generic',
      osImage: 'Ubuntu 24.04 LTS',
      runtime: 'containerd 1.7.18',
      cgroup: 'v2 (cgroup2fs)',
      kubeletVersion: 'v1.23.17',
      cniConfigFiles: ['10-calico.conflist'],
      cniMtu: 1440,
      staticPods: [{ component: 'kube-apiserver', image: 'registry.k8s.io/kube-apiserver:v1.23.17' }],
      kernelModules: ['br_netfilter', 'overlay'],
    });
  });

  it('returns null for absent facts and null fields for absent or malformed values, never defaults', () => {
    expect(readFacts(silentNode.facts)).toBeNull();
    const facts = readFacts({ kernel: 42, runtime: 'containerd', cni: { config_files: 'x' }, static_pods: null });
    expect(facts).toMatchObject({
      kernel: null,
      runtime: null,
      cgroup: null,
      cniConfigFiles: null,
      cniMtu: null,
      staticPods: null,
      kernelModules: null,
    });
  });
});

describe('readReport', () => {
  it('reads probes, the upgrade window and conditions', () => {
    const report = readReport(upgradingNode.report);
    expect(report?.upgradeWindow).toEqual({
      active: true,
      since: '2026-12-15T09:55:00Z',
      reasons: ['cordoned', 'kubelet-version-changed'],
    });
    expect(report?.probes).toEqual({
      crossNodeSuccess: null,
      dnsSuccess: null,
      largePayloadSuccess: null,
      apiServerLatencyMs: 30,
    });
    expect(readReport(cpNode.report)?.conditions[0]).toMatchObject({ type: 'Reporting', status: 'True', reason: 'Ok' });
  });

  it('treats missing sections as unknown', () => {
    expect(readReport(null)).toBeNull();
    expect(readReport({ agentVersion: '0.3.0' })).toEqual({
      agentVersion: '0.3.0',
      reportedAt: null,
      probes: null,
      upgradeWindow: null,
      conditions: [],
    });
  });

  it('always lists cross-node (null when absent, never healthy) and the other ratios when present', () => {
    expect(probeRatios(readReport(cpNode.report)?.probes ?? null)).toEqual([
      { label: 'Cross-node', value: 1 },
      { label: 'DNS', value: 0.985 },
      { label: 'Large payload', value: 1 },
    ]);
    expect(probeRatios(readReport(upgradingNode.report)?.probes ?? null)).toEqual([{ label: 'Cross-node', value: null }]);
    expect(probeRatios(null)).toEqual([{ label: 'Cross-node', value: null }]);
  });
});

describe('canaryPeers', () => {
  const report = (status: string, reason: string) =>
    readReport({ conditions: [{ type: 'CanaryPeers', status, reason, message: 'hint' }] });

  it('is ok when the peer list was delivered', () => {
    expect(canaryPeers(readReport(cpNode.report))).toMatchObject({ state: 'ok', label: 'Canary peers delivered' });
  });

  it.each(['Forbidden', 'Unauthorized', 'Unreachable', 'Rejected', 'Error', 'NoLocalCanary'])(
    'warns when delivery failed with %s: the canary mesh is down',
    (reason) => {
      const view = canaryPeers(report('False', reason));
      expect(view).toMatchObject({ state: 'investigate', label: `Canary mesh down: ${reason}`, message: 'hint' });
      expect(view?.explanation).toMatch(/Pod-to-pod probes from this node have no data/);
    },
  );

  it('is pending while unknown, and absent without the condition', () => {
    expect(canaryPeers(report('Unknown', 'Pending'))).toMatchObject({ state: 'progress', label: 'Canary peers pending' });
    expect(canaryPeers(readReport(silentNode.report))).toBeNull();
    expect(canaryPeers(readReport({ conditions: [] }))).toBeNull();
  });
});

describe('states', () => {
  it('maps readiness and agent states to labels', () => {
    expect(readyState(true)).toEqual({ state: 'ok', label: 'Ready' });
    expect(readyState(false)).toEqual({ state: 'failed', label: 'Not ready' });
    expect(readyState(null)).toEqual({ state: 'unknown', label: 'Unknown' });
    expect(agentState(silentNode.agent)).toEqual({ state: 'investigate', label: 'Silent' });
    expect(agentState({ state: 'missing' })).toEqual({ state: 'unknown', label: 'Missing' });
  });

  it('ages the lease on core clock time only', () => {
    expect(leaseAgeNow(silentNode.agent, 1_000, 6_000)).toBe(100);
    expect(leaseAgeNow({ state: 'missing' }, 0, 10)).toBeNull();
  });

  it('labels taints', () => {
    expect(taintLabel({ key: 'dedicated', value: 'gpu', effect: 'NoExecute' })).toBe('dedicated=gpu:NoExecute');
    expect(taintLabel({ key: 'node-role.kubernetes.io/master', effect: 'NoSchedule' })).toBe(
      'node-role.kubernetes.io/master:NoSchedule',
    );
  });
});
