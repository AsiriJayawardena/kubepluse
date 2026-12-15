import { describe, expect, it } from 'vitest';

import { assessmentFixture, criticalFinding, kbListFixture, pdbFinding, resolvedFinding } from '../../test/fixtures';
import {
  DEFAULT_FILTERS,
  filterChoices,
  filterFindings,
  kubectlManifest,
  readAnalyzerErrors,
  readCoverage,
  TARGET_VERSION_PATTERN,
  targetVersionOptions,
} from './readinessModel';

describe('targetVersionOptions', () => {
  it('offers KB versions above the cluster minor, the next minor, and assessed targets', () => {
    expect(targetVersionOptions('v1.23.17', kbListFixture.items, [])).toEqual(['1.24', '1.25']);
    expect(targetVersionOptions('v1.23.17', [], ['1.27'])).toEqual(['1.24', '1.27']);
    expect(targetVersionOptions('v1.31.2', kbListFixture.items, ['1.32'])).toEqual(['1.32']);
  });

  it('uses every known version when the cluster version is unknown', () => {
    expect(targetVersionOptions(null, kbListFixture.items, [])).toEqual(['1.24', '1.25']);
    expect(targetVersionOptions(null, undefined, [])).toEqual([]);
  });

  it('matches core target_version pattern', () => {
    expect(TARGET_VERSION_PATTERN.test('1.24')).toBe(true);
    expect(TARGET_VERSION_PATTERN.test('v1.24')).toBe(false);
    expect(TARGET_VERSION_PATTERN.test('1.24.1')).toBe(false);
  });
});

describe('kubectlManifest', () => {
  it('writes an UpgradeAssessment as docs/specs/crds.md defines it', () => {
    expect(kubectlManifest('1.24')).toBe(
      [
        "kubectl apply -f - <<'EOF'",
        'apiVersion: kubepulse.example.io/v1alpha1',
        'kind: UpgradeAssessment',
        'metadata:',
        '  name: to-1-24',
        'spec:',
        '  targetVersion: "1.24"',
        '  scope: cluster',
        '  includeReadiness: true',
        'EOF',
      ].join('\n'),
    );
  });
});

describe('readCoverage', () => {
  it('reads the analyzer coverage block', () => {
    expect(readCoverage(assessmentFixture.coverage)).toEqual({
      applicable: 16,
      evaluated: 15,
      fired: 2,
      manual: 1,
      skipped: 0,
      manualIds: ['k8s-1.24-manual-review'],
      notEvaluated: [],
      notApplicable: [{ kbId: 'addon-calico-kernel-minimum', reason: 'when_detected: no workload matches' }],
    });
  });

  it('is null when coverage is absent and tolerates odd shapes', () => {
    expect(readCoverage(null)).toBeNull();
    expect(readCoverage({ applicable_entries: '16', not_evaluated: [{ object: { kind: 'Node', name: 'a' } }] })).toMatchObject({
      applicable: null,
      notEvaluated: [{ kbId: 'unknown', object: 'Node a', field: null, reason: null }],
    });
  });

  it('reads analyzer errors, with node links for Node objects', () => {
    expect(readAnalyzerErrors(assessmentFixture.errors)).toEqual([
      {
        error: 'missing_facts',
        kbId: 'k8s-1.32-kubelet-runonce-config-removed',
        object: 'Node worker-1',
        node: 'worker-1',
        field: 'kubelet.config.runOnce',
        detail: 'kubelet.config.runOnce is null or absent for node worker-1',
      },
    ]);
  });
});

describe('finding filters', () => {
  const all = [criticalFinding, pdbFinding, resolvedFinding];

  it('shows open findings by default', () => {
    expect(filterFindings(all, DEFAULT_FILTERS).map((f) => f.id)).toEqual([criticalFinding.id, pdbFinding.id]);
  });

  it('filters by minimum severity, namespace (cluster-scoped included) and kind', () => {
    const open = { ...DEFAULT_FILTERS, status: 'all' as const };
    expect(filterFindings(all, { ...open, minSeverity: 'high' }).map((f) => f.severity)).toEqual(['critical', 'high']);
    expect(filterFindings(all, { ...open, namespace: '' }).map((f) => f.id)).toEqual([criticalFinding.id, resolvedFinding.id]);
    expect(filterFindings(all, { ...open, namespace: 'shop' }).map((f) => f.id)).toEqual([pdbFinding.id]);
    expect(filterFindings(all, { ...open, kind: 'BGPPeer' }).map((f) => f.id)).toEqual([criticalFinding.id]);
  });

  it('lists the namespaces and kinds present, cluster-scoped first', () => {
    expect(filterChoices(all)).toEqual({ namespaces: ['', 'shop'], kinds: ['BGPPeer', 'Node', 'PodDisruptionBudget'] });
  });
});
