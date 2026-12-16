import { describe, expect, it } from 'vitest';

import { componentName, describeNotApplicable, parseDetectSpec, parseNotApplicableReason } from './readinessModel';

// Reason texts exactly as core writes them (core/kubepulse/prechange/addons.py not_applicable_reason).
const CALICO = 'when_detected: no workload matches DaemonSet name=calico-node container=calico-node image_regex=calico/node:v?\\d+\\.\\d+\\.\\d+';
const UNLESS = 'unless_detected: DaemonSet/kube-system/cilium matches DaemonSet namespace=kube-system name=cilium';

describe('parseDetectSpec', () => {
  it('reads the kind and the key=value parts, regexes included', () => {
    expect(parseDetectSpec('DaemonSet name=calico-node container=calico-node image_regex=calico/node:v?\\d+')).toEqual({
      kind: 'DaemonSet',
      namespace: null,
      name: 'calico-node',
      nameRegex: null,
      container: 'calico-node',
      imageRegex: 'calico/node:v?\\d+',
    });
  });

  it('tells name from name_regex', () => {
    expect(parseDetectSpec('Deployment namespace=ingress name_regex=^ingress-nginx')).toMatchObject({
      kind: 'Deployment',
      namespace: 'ingress',
      name: null,
      nameRegex: '^ingress-nginx',
    });
  });
});

describe('parseNotApplicableReason', () => {
  it('reads when_detected with no match', () => {
    expect(parseNotApplicableReason(CALICO)).toMatchObject({ condition: 'when_detected', matched: null, spec: { name: 'calico-node' } });
  });

  it('reads unless_detected with the workload that matched', () => {
    expect(parseNotApplicableReason(UNLESS)).toMatchObject({ condition: 'unless_detected', matched: 'DaemonSet/kube-system/cilium' });
  });

  it('returns null for text it does not know', () => {
    expect(parseNotApplicableReason('when_detected: no workload matches')).toBeNull();
    expect(parseNotApplicableReason('something else')).toBeNull();
    expect(parseNotApplicableReason(null)).toBeNull();
  });
});

describe('describeNotApplicable: human text from the condition', () => {
  it('names the add-on and what was not found', () => {
    expect(describeNotApplicable('addon-calico-kernel-minimum', CALICO, 'calico')).toBe(
      "Not applicable: Calico isn't detected (no calico-node DaemonSet found).",
    );
  });

  it('falls back to the add-on name in the KB id when the KB entry is not loaded', () => {
    expect(describeNotApplicable('addon-cilium-kernel-minimum', CALICO.replace(/calico-node/g, 'cilium'))).toBe(
      "Not applicable: Cilium isn't detected (no cilium DaemonSet found).",
    );
  });

  it('mentions the namespace and the container when there is no name', () => {
    expect(
      describeNotApplicable('k8s-x', 'when_detected: no workload matches Deployment namespace=kube-system container=coredns', 'coredns'),
    ).toBe("Not applicable: CoreDNS isn't detected (no Deployment with a coredns container found in namespace kube-system).");
  });

  it('names the matching workload for unless_detected', () => {
    expect(describeNotApplicable('addon-calico-x', UNLESS, 'calico')).toBe(
      'Not applicable: DaemonSet kube-system/cilium is present, and this entry does not apply when it is.',
    );
  });

  it('keeps an unreadable reason as is, never inventing one', () => {
    expect(describeNotApplicable('k8s-x', 'odd reason', 'kubelet')).toBe('Not applicable: odd reason');
    expect(describeNotApplicable('k8s-x', null)).toBe('Not applicable to this cluster.');
  });
});

describe('componentName', () => {
  it.each([
    ['calico', 'x', 'Calico'],
    ['coredns', 'x', 'CoreDNS'],
    [null, 'addon-kyverno-something', 'Kyverno'],
    ['containerd', 'x', 'Containerd'],
    [null, 'k8s-1.34-x', null],
  ] as const)('%s / %s → %s', (component, kbId, expected) => {
    expect(componentName(component, kbId)).toBe(expected);
  });
});
